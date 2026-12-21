import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

from memory_center import session_upload


def test_incremental_checkpoint_and_retry(tmp_path):
    db = tmp_path / 'state.db'
    conn = sqlite3.connect(db)
    conn.executescript('CREATE TABLE sessions(id TEXT PRIMARY KEY, title TEXT); CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL); INSERT INTO sessions VALUES ("s1", "Test"); INSERT INTO messages VALUES (1,"s1","user","hello",1); INSERT INTO messages VALUES (2,"s1","assistant","answer",2);')
    conn.close()
    checkpoint = tmp_path / 'checkpoint.json'
    with patch.object(session_upload.remote_client, 'enabled', return_value=True), patch.object(session_upload.remote_client, '_request', side_effect=OSError('offline')):
        assert not session_upload.upload(db, checkpoint, 'agent-1', 's1')['ok']
    assert not checkpoint.exists()
    sent = []
    with patch.object(session_upload.remote_client, 'enabled', return_value=True), patch.object(session_upload.remote_client, '_request', side_effect=lambda method, path, payload: sent.append((path, payload)) or {'ok': True, 'last_message_id': 2}):
        assert session_upload.upload(db, checkpoint, 'agent-1', 's1')['ok']
        assert session_upload.upload(db, checkpoint, 'agent-1', 's1')['uploaded'] == 0
    assert len(sent) == 1
    assert sent[0][0] == 'tools/session_upload'
    assert [m['message_id'] for m in sent[0][1]['messages']] == [1, 2]
    assert json.loads(checkpoint.read_text())['agent-1:s1'] == 2
    assert sqlite3.connect(db).execute('PRAGMA query_only').fetchone() is not None


def test_remote_recall_hook_uses_lexical_first(tmp_path):
    from memory_center import hooks, remote_client
    from memory_center.config import Config
    cfg = Config(enabled=True)
    cfg.pre_llm['enabled'] = True
    old = hooks._cfg
    hooks._cfg = lambda: cfg
    try:
        with patch.object(remote_client, 'enabled', return_value=True), patch.object(remote_client, 'tool', return_value={'ok': True, 'results': [{'title': 'Found', 'snippet': 'remote fact', 'source': 'memory', 'score': 1}]}) as call, patch.object(hooks, '_sync_native'), patch.object(hooks, '_secret_precheck'):
            out = hooks.pre_llm_call(user_message='remote fact')
        assert 'remote fact' in str(out)
        assert call.call_args.args[0] == 'vault_search'
    finally:
        hooks._cfg = old
