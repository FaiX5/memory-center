"""Opt-in read-only state.db tail upload with client-side acknowledgements."""

import json
import os
import sqlite3
from pathlib import Path

from . import remote_client, secret_vault
from .archival import _message_record
from .redaction import scrub_detail


def upload(state_db: Path, checkpoint: Path, agent_id: str, session_id: str, *, cfg=None, batch_size: int = 50) -> dict:
    """Upload a bounded batch; advance only after server acknowledgement."""
    if not agent_id or not session_id or not remote_client.enabled():
        return {"ok": False, "error": "remote upload disabled or identity missing"}
    key = f"{agent_id}:{session_id}"
    try:
        positions = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
        previous = int(positions.get(key, 0))
        db = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try:
            session = db.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
            if session is None:
                return {"ok": False, "error": "session not found"}
            rows = db.execute('SELECT * FROM messages WHERE session_id=? AND id>? ORDER BY id LIMIT ?', (session_id, previous, max(1, min(batch_size, 200)))).fetchall()
        finally:
            db.close()
        if not rows:
            return {"ok": True, "uploaded": 0}
        messages = [_message_record(dict(row), include_tool_output=False) for row in rows]
        # Apply the same JSON and known-value policies used by the local hooks.
        messages = scrub_detail(messages)
        if cfg is not None:
            values = secret_vault.all_values(cfg)
            messages = json.loads(secret_vault.redact_text(json.dumps(messages), values))
        payload = {"agent_id": agent_id, "session_id": session_id,
                   "session": scrub_detail({"title": dict(session).get("title") or ""}),
                   "messages": messages, "after_message_id": previous}
        response = remote_client._request('POST', 'tools/session_upload', payload)
        last = int(rows[-1]['id'])
        if not isinstance(response, dict) or response.get('ok') is not True or int(response.get('last_message_id', -1)) != last:
            return {"ok": False, "error": "upload acknowledgement mismatch"}
        positions[key] = last
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        temporary = checkpoint.with_name(checkpoint.name + '.tmp')
        with temporary.open('w') as output:
            os.chmod(temporary, 0o600)
            json.dump(positions, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, checkpoint)
        return {"ok": True, "uploaded": len(messages), "last_message_id": last}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
