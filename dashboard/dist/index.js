(function () {
  "use strict";
  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;
  const React = SDK.React;
  const h = React.createElement;
  const { useState, useEffect } = SDK.hooks;
  const { Card, CardHeader, CardTitle, CardContent, Badge, Button } = SDK.components;
  const API = "/api/plugins/memory_center";

  function useJson(url) {
    const [data, setData] = useState(null);
    const [error, setError] = useState(null);
    const [loading, setLoading] = useState(true);
    useEffect(() => {
      if (!url) {
        setData(null);
        setError(null);
        setLoading(false);
        return;
      }
      let alive = true;
      setLoading(true);
      SDK.fetchJSON(url)
        .then((j) => {
          if (!alive) return;
          if (j && j.ok === false) setError(j.error || "request failed");
          else setData(j);
        })
        .catch((e) => { if (alive) setError(String(e)); })
        .finally(() => { if (alive) setLoading(false); });
      return () => { alive = false; };
    }, [url]);
    return { data, error, loading };
  }

  function Notice({ children }) {
    return h(Card, { className: "mc-card" }, h(CardContent, null, h("p", { className: "mc-muted" }, children)));
  }
  function Loading() { return h(Notice, null, "Loading…"); }
  function Failure({ error }) { return h(Notice, null, "Could not load: " + error); }
  function Stat({ label, value }) {
    return h(Card, { className: "mc-stat" },
      h(CardContent, null,
        h("div", { className: "mc-stat-value" }, String(value)),
        h("div", { className: "mc-stat-label" }, label)
      ));
  }
  function BadgeText({ text }) { return h(Badge, null, text); }
  function when(ts) { return ts ? new Date(Number(ts) * 1000).toLocaleString() : "—"; }

  function Overview() {
    const { data, error, loading } = useJson(API + "/overview");
    if (loading) return h(Loading);
    if (error) return h(Failure, { error });
    const health = data.health || {};
    const checks = health.checks || {};
    return h("div", { className: "mc-grid" },
      h("div", null,
        h("div", { className: "mc-hero" },
          h("h1", null, "Memory Center"),
          h("p", { className: "mc-muted" },
            data.plugin_enabled ? "Plugin enabled" : "Plugin disabled (Phase 4 gate)")
        ),
        h("div", { className: "mc-stats" },
          h(Stat, { label: "Memory notes", value: data.memory_notes }),
          h(Stat, { label: "Ledger events", value: data.ledger.present ? data.ledger.events : 0 }),
          h(Stat, { label: "Chat sessions", value: data.state_db.present ? data.state_db.sessions : 0 }),
          h(Stat, { label: "Vault chunks", value: data.rag.present ? data.rag.vault : 0 })
        )
      ),
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Health")),
        h(CardContent, null,
          h("ul", { className: "mc-list" },
            Object.entries(checks).map(function (entry) {
              return h("li", { key: entry[0] },
                h(BadgeText, { text: entry[1] ? "ok" : "missing" }), " ", entry[0]);
            })
          ),
          h("p", { className: "mc-muted" },
            "Disk free: " + ((health.disk && health.disk.free_gb) !== null && health.disk ? health.disk.free_gb : "?") +
            " GB · load: " + ((health.load || [0])[0])
          )
        )
      )
    );
  }

  function Memories() {
    const notesQuery = useJson(API + "/memories?limit=200");
    const versionsQuery = useJson(API + "/versions?limit=200");
    const extractionQuery = useJson(API + "/extraction-status");
    const quarantineQuery = useJson(API + "/quarantined?limit=200");

    if (notesQuery.loading) return h(Loading);
    if (notesQuery.error) return h(Failure, { error: notesQuery.error });

    const notes = (notesQuery.data && notesQuery.data.notes) || [];
    const versionRows = (versionsQuery.data && versionsQuery.data.versions) || [];
    const extraction = extractionQuery.data || {};
    const quarantined = (quarantineQuery.data && quarantineQuery.data.items) || [];
    const loadingSecondary = versionsQuery.loading || extractionQuery.loading || quarantineQuery.loading;

    return h("div", null,
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Memory notes (" + notes.length + ")")),
        h(CardContent, null,
          notes.length
            ? h("div", { className: "mc-list" },
                notes.map(function (note) {
                  return h("div", { className: "mc-row", key: note.id },
                    h("div", null,
                      h("div", null, note.title || note.id),
                      h("div", { className: "mc-muted" }, note.path),
                      h("div", { className: "mc-muted" },
                        "v" + (note.latest_seq || "?") + " · " +
                        (note.latest_action || "no ledger version") +
                        (note.latest_reason ? " · " + note.latest_reason : "")
                      )
                    ),
                    h("div", { className: "mc-badges" },
                      h(BadgeText, { text: note.type }),
                      h(BadgeText, { text: note.status }),
                      h(BadgeText, { text: note.trust }),
                      h(BadgeText, { text: note.versions > 1 ? "V" + note.versions + " · merged" : "V" + (note.latest_seq || 1) })
                    ),
                    h("code", { className: "mc-mono" }, note.content_hash)
                  );
                })
              )
            : h("p", { className: "mc-muted" }, "No memory notes found in the vault memory directory.")
        )
      ),
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Version history (" + versionRows.length + ")")),
        h(CardContent, null,
          versionsQuery.loading
            ? h(Notice, null, "Loading version history…")
            : versionsQuery.error
              ? h(Failure, { error: versionsQuery.error })
              : versionRows.length
                ? h("ul", { className: "mc-list" },
                    versionRows.slice(0, 200).map(function (v) {
                      return h("li", { key: v.id },
                        h("div", null,
                          "V" + v.seq + " · " + (v.action || "") +
                          (v.reason ? " · " + v.reason : "") +
                          " · " + when(v.created_at)
                        ),
                        h("div", { className: "mc-mono" },
                          v.memory_id + " · " + (v.path || "") + " · " + (v.bytes || 0) + " bytes"
                        ),
                        v.status ? h("div", { className: "mc-muted" }, "status: " + v.status) : null,
                        v.snapshot
                          ? h("details", { className: "mc-provenance" },
                              h("summary", null, "Snapshot"),
                              h("pre", { className: "mc-mono" },
                                String(v.snapshot).slice(0, 2000) +
                                (String(v.snapshot).length > 2000 ? "…" : "")
                              )
                            )
                          : null
                      );
                    })
                  )
                : h(Notice, null, "No ledger versions yet.")
        )
      ),
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Extraction status")),
        h(CardContent, null,
          extractionQuery.loading
            ? h(Notice, null, "Loading extraction status…")
            : extractionQuery.error
              ? h(Failure, { error: extractionQuery.error })
              : !extraction.present
                ? h(Notice, null, extraction.status || "No ledger yet.")
                : h("div", null,
                    h("div", { className: "mc-stats" },
                      h(Stat, { label: "Pending", value: (extraction.counts && extraction.counts.pending) || 0 }),
                      h(Stat, { label: "Running", value: (extraction.counts && extraction.counts.running) || 0 }),
                      h(Stat, { label: "Done", value: (extraction.counts && extraction.counts.done) || 0 }),
                      h(Stat, { label: "Failed", value: (extraction.counts && extraction.counts.failed) || 0 }),
                      h(Stat, { label: "Checkpoints", value: extraction.checkpoints || 0 }),
                      h(Stat, { label: "Results", value: extraction.results || 0 })
                    ),
                    (extraction.recent_jobs || []).length
                      ? h("ul", { className: "mc-list" },
                          extraction.recent_jobs.slice(0, 20).map(function (job) {
                            return h("li", { key: job.id },
                              h("span", { className: "mc-mono" }, when(job.updated_at)),
                              " ", job.status, " · job ", job.id,
                              " · message ", job.message_id,
                              job.last_error
                                ? h("div", { className: "mc-warn" }, String(job.last_error).slice(0, 300))
                                : null
                            );
                          })
                        )
                      : h("p", { className: "mc-muted" }, "No extraction jobs recorded.")
                  )
        )
      ),
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Quarantined memories (" + quarantined.length + ")")),
        h(CardContent, null,
          quarantineQuery.loading
            ? h(Notice, null, "Loading quarantined memories…")
            : quarantineQuery.error
              ? h(Failure, { error: quarantineQuery.error })
              : quarantined.length
                ? h("table", { className: "mc-table" },
                    h("thead", null, h("tr", null,
                      h("th", null, "ID"), h("th", null, "Path"), h("th", null, "Reason"),
                      h("th", null, "Bytes"), h("th", null, "SHA-256"), h("th", null, "Created")
                    )),
                    h("tbody", null, quarantined.slice(0, 200).map(function (q) {
                      return h("tr", { key: q.id },
                        h("td", { className: "mc-mono" }, String(q.id)),
                        h("td", null, q.path),
                        h("td", null, q.reason),
                        h("td", { className: "mc-mono" }, String(q.bytes)),
                        h("td", { className: "mc-mono" }, String(q.sha256 || "").slice(0, 16)),
                        h("td", { className: "mc-mono" }, when(q.created_at))
                      );
                    }))
                  )
                : h(Notice, null, "No quarantined memories.")
        )
      ),
      loadingSecondary ? h("p", { className: "mc-muted" }, "Loading ledger details…") : null
    );
  }

  function Search() {
    const [q, setQ] = useState("");
    const [submitted, setSubmitted] = useState("");
    const [archives, setArchives] = useState(false);
    const [proposed, setProposed] = useState(false);
    const url = submitted
      ? API + "/search?q=" + encodeURIComponent(submitted) +
        "&limit=10&include_archives=" + (archives ? "true" : "false") +
        "&include_proposed=" + (proposed ? "true" : "false")
      : null;
    const { data, error, loading } = useJson(url);
    const run = function () { if (q.trim()) setSubmitted(q.trim()); };
    const result = data && data.result ? data.result : null;
    const hits = result && result.results ? result.results : [];
    const exclusions = result && result.exclusions ? result.exclusions : [];
    const counts = (result && result.counts) || {};
    return h("div", null,
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Retrieval")),
        h(CardContent, null,
          h("div", { className: "mc-row" },
            h("input", {
              className: "mc-input",
              placeholder: "Search memory notes…",
              value: q,
              onChange: function (e) { setQ(e.target.value); },
              onKeyDown: function (e) { if (e.key === "Enter") run(); }
            }),
            h(Button, { onClick: run, disabled: loading }, "Search")
          ),
          h("label", { className: "mc-muted", style: { display: "flex", gap: ".75rem", alignItems: "center", marginTop: ".5rem" } },
            h("span", null,
              h("input", { type: "checkbox", checked: archives, onChange: function (e) { setArchives(e.target.checked); } }),
              " Include archived transcripts"
            ),
            h("span", null,
              h("input", { type: "checkbox", checked: proposed, onChange: function (e) { setProposed(e.target.checked); } }),
              " Include proposed memories"
            )
          ),
          h("p", { className: "mc-muted" },
            "Lexical + metadata search. Semantic retrieval stays opt-in on the CLI. " +
            "Proposed memories are excluded by default."
          )
        )
      ),
      loading ? h(Loading) : null,
      error ? h(Failure, { error: error }) : null,
      result ? h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Results (" + hits.length + ")")),
        h(CardContent, null,
          h("details", { className: "mc-provenance", open: true },
            h("summary", null,
              "Provenance — " + result.mode + " · " + result.duration_ms + "ms · " +
              hits.length + " result(s) · " + exclusions.length + " exclusion(s)" +
              (result.fallback_reason ? " · " + result.fallback_reason : "")
            ),
            h("table", { className: "mc-table" },
              h("thead", null, h("tr", null,
                h("th", null, "Field"), h("th", null, "Value")
              )),
              h("tbody", null,
                h("tr", null, h("td", null, "Mode"), h("td", { className: "mc-mono" }, String(result.mode || ""))),
                h("tr", null, h("td", null, "Duration"), h("td", { className: "mc-mono" }, String(result.duration_ms) + "ms")),
                h("tr", null, h("td", null, "Query"), h("td", null, String(result.query_used || result.query || ""))),
                h("tr", null, h("td", null, "Limit"), h("td", { className: "mc-mono" }, String(result.limit_requested || result.limit))),
                h("tr", null, h("td", null, "Corpus"), h("td", { className: "mc-mono" }, String((counts.vault || 0) + " vault, " + (counts.native || 0) + " native, " + (counts.projects || 0) + " projects, " + (counts.rag_rows || 0) + " RAG rows"))),
                h("tr", null, h("td", null, "Options"), h("td", { className: "mc-mono" },
                  "archives=" + (archives ? "true" : "false") + " · proposed=" + (proposed ? "true" : "false"))),
                h("tr", null, h("td", null, "Semantic"), h("td", { className: "mc-mono" },
                  (result.semantic ? "on" : "off") + (result.fallback_reason ? " · " + result.fallback_reason : ""))),
                result.fallback_reason
                  ? h("tr", null, h("td", null, "Fallback"), h("td", { className: "mc-warn" }, String(result.fallback_reason)))
                  : null
              )
            ),
            hits.length
              ? h("div", { className: "mc-list" },
                  hits.map(function (hit, i) {
                    return h("div", { className: "mc-row", key: i },
                      h("div", null,
                        h("div", null, hit.path || hit.source),
                        h("div", { className: "mc-muted" },
                          (hit.method || hit.mode || "lexical") + " · " + hit.index_mode +
                          " · score " + Number(hit.score || 0).toFixed(3) +
                          (hit.trust ? " · " + hit.trust : "") +
                          (hit.status ? " · " + hit.status : "")
                        ),
                        hit.rag_stale ? h("div", { className: "mc-warn" }, "stale RAG cache; disk note is authoritative") : null,
                        h("div", { className: "mc-mono" },
                          "components: " + Object.entries(hit.components || {}).map(function (pair) {
                            return pair[0] + "=" + (typeof pair[1] === "number" ? Number(pair[1]).toFixed(4) : pair[1]);
                          }).join(" · ")
                        ),
                        hit.snippet || hit.body || ""
                      ),
                      h("div", { className: "mc-badges" },
                        h(BadgeText, { text: String(hit.method || hit.mode || "lexical") }),
                        h(BadgeText, { text: String(hit.trust || "active") })
                      )
                    );
                  })
                )
              : h("p", { className: "mc-muted" }, "No matches."),
            exclusions.length
              ? h("details", { className: "mc-provenance" },
                  h("summary", null, "Exclusions (" + exclusions.length + ")"),
                  h("table", { className: "mc-table" },
                    h("thead", null, h("tr", null, h("th", null, "Source / id"), h("th", null, "Reason"), h("th", null, "Score"), h("th", null, "Limit"))),
                    h("tbody", null, exclusions.slice(0, 50).map(function (e, i) {
                      return h("tr", { key: i },
                        h("td", null, h("code", { className: "mc-mono" }, String(e.source || e.id || ""))),
                        h("td", null, String(e.reason || "")),
                        h("td", { className: "mc-mono" }, String(e.score)),
                        h("td", { className: "mc-mono" }, String(e.limit || ""))
                      );
                    }))
                  )
                )
              : h("p", { className: "mc-muted" }, "No exclusions.")
          )
        )
      ) : null
    );
  }

  function History() {
    const [q, setQ] = useState("");
    const [submitted, setSubmitted] = useState("");
    const [transcripts, setTranscripts] = useState(true);
    const recent = useJson(API + "/history?limit=50");
    const url = submitted
      ? API + "/history/search?q=" + encodeURIComponent(submitted) + "&limit=20&include_transcripts=" + (transcripts ? "true" : "false")
      : null;
    const search = useJson(url);
    const run = function () { if (q.trim()) setSubmitted(q.trim()); };
    const result = search.data && search.data.result ? search.data.result : null;
    const sessions = (recent.data && recent.data.sessions) || [];
    return h("div", null,
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Conversation search")),
        h(CardContent, null,
          h("div", { className: "mc-row" },
            h("input", {
              className: "mc-input",
              placeholder: "Search SQLite messages and transcripts…",
              value: q,
              onChange: function (e) { setQ(e.target.value); },
              onKeyDown: function (e) { if (e.key === "Enter") run(); }
            }),
            h(Button, { onClick: run, disabled: search.loading }, "Search")
          ),
          h("label", { className: "mc-muted", style: { display: "flex", gap: ".4rem", alignItems: "center", marginTop: ".5rem" } },
            h("input", { type: "checkbox", checked: transcripts, onChange: function (e) { setTranscripts(e.target.checked); } }),
            " Include transcript files"
          ),
          h("p", { className: "mc-muted" },
            "Read-only lexical search. SQLite is the full conversation archive; transcripts are the historical layer. Recent sessions come from /history."
          )
        )
      ),
      recent.loading ? h(Loading) : null,
      recent.error ? h(Failure, { error: recent.error }) : null,
      sessions.length
        ? h(Card, { className: "mc-card" },
            h(CardHeader, null, h(CardTitle, null, "Recent sessions (" + sessions.length + ")")),
            h(CardContent, null,
              h("table", { className: "mc-table" },
                h("thead", null, h("tr", null,
                  h("th", null, "Session"), h("th", null, "Source"), h("th", null, "Title"),
                  h("th", null, "Messages"), h("th", null, "Last activity"), h("th", null, "State")
                )),
                h("tbody", null, sessions.slice(0, 50).map(function (s) {
                  return h("tr", { key: s.id },
                    h("td", { className: "mc-mono" }, s.id),
                    h("td", null, s.source),
                    h("td", null, s.title || ""),
                    h("td", null, String(s.message_count || 0)),
                    h("td", { className: "mc-mono" }, when(s.last_activity_at || s.started_at)),
                    h("td", null, s.archived ? "archived" : "active")
                  );
                }))
              )
            )
          )
        : recent.data ? h(Notice, null, "No recent sessions found.") : null,
      search.loading ? h(Loading) : null,
      search.error ? h(Failure, { error: search.error }) : null,
      result
        ? h(Card, { className: "mc-card" },
            h(CardHeader, null, h(CardTitle, null, "Hits (" + result.counts.messages + " messages, " + result.counts.transcripts + " transcripts)")),
            h(CardContent, null,
              h("p", { className: "mc-muted" },
                result.mode + " · state_db_ok=" + result.counts.state_db_ok +
                (result.transcript_error && result.transcript_error !== "ok" ? " · transcripts=" + result.transcript_error : "")
              ),
              result.message_hits.length
                ? h("ul", { className: "mc-list" },
                    result.message_hits.map(function (m, i) {
                      return h("li", { key: "m" + i },
                        h("div", null,
                          h("div", null, (m.role || "?") + " · " + (m.source || m.session_id)),
                          h("div", { className: "mc-mono" }, String(m.timestamp)),
                          h("div", { className: "mc-muted" }, m.snippet || "")
                        ),
                        m.has_compacted_summary ? h("div", { className: "mc-warn" }, "compaction summary present") : null
                      );
                    })
                  )
                : h("p", { className: "mc-muted" }, "No message matches."),
              result.transcript_hits.length
                ? h("ul", { className: "mc-list" },
                    result.transcript_hits.map(function (t, i) {
                      return h("li", { key: "t" + i },
                        h("div", null,
                          h("div", null, t.path),
                          h("div", { className: "mc-mono" }, t.matches + " matches · " + t.source),
                          h("div", { className: "mc-muted" }, t.snippet || "")
                        )
                      );
                    })
                  )
                : null
            )
          )
        : submitted
        ? h(Card, { className: "mc-card" }, h(CardContent, null, h("p", { className: "mc-muted" }, "No matches.")))
        : null
    );
  }

  function Activity() {
    const { data, error, loading } = useJson(API + "/activity?limit=100");
    if (loading) return h(Loading);
    if (error) return h(Failure, { error });
    if (!data.present) return h(Notice, null, data.status || "No ledger yet.");
    const events = data.events || [];
    if (!events.length) return h(Notice, null, "No memory activity recorded yet.");
    return h(Card, { className: "mc-card" },
      h(CardHeader, null, h(CardTitle, null, "Memory activity (" + events.length + ")")),
      h(CardContent, null,
        h("ul", { className: "mc-list" },
          events.map(function (e) {
            return h("li", { key: e.id },
              h("span", { className: "mc-mono" }, new Date(e.ts * 1000).toLocaleString()),
              " ", e.action, " ", e.memory_id || "", " ",
              h(BadgeText, { text: e.status })
            );
          })
        )
      )
    );
  }

  function Health() {
    const { data, error, loading } = useJson(API + "/health");
    if (loading) return h(Loading);
    if (error) return h(Failure, { error });
    const disk = data.disk || {};
    const mem = data.memory_kb || {};
    const total = mem.MemTotal || 0;
    const avail = mem.MemAvailable || 0;
    const usedPct = total ? Math.round((1 - avail / total) * 100) : 0;
    return h("div", { className: "mc-grid" },
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Resources")),
        h(CardContent, null,
          h("ul", { className: "mc-list" },
            h("li", null, "Load 1m: ", data.load ? data.load[0] : 0),
            h("li", null, "Memory used: " + usedPct + "%"),
            h("li", null, "Disk free: " + (disk.free_gb !== null ? disk.free_gb : "?") + " GB (" + (disk.used_pct !== null ? disk.used_pct : "?") + "% used)")
          )
        )
      ),
      h(Card, { className: "mc-card" },
        h(CardHeader, null, h(CardTitle, null, "Checks")),
        h(CardContent, null,
          h("ul", { className: "mc-list" },
            Object.entries(data.checks || {}).map(function (entry) {
              return h("li", { key: entry[0] }, h(BadgeText, { text: entry[1] ? "ok" : "missing" }), " ", entry[0]);
            })
          )
        )
      )
    );
  }

  function Projects() {
    const { data, error, loading } = useJson(API + "/projects");
    if (loading) return h(Loading);
    if (error) return h(Failure, { error });
    const projects = (data && data.projects) || [];
    if (!projects.length) return h(Notice, null, (data && data.status) || "No projects yet.");
    return h("div", { className: "mc-grid" },
      projects.map(function (p) {
        const milestones = p.milestones || [];
        const decisions = p.decisions || [];
        return h("div", { key: p.id, className: "mc-card" },
          h("div", { className: "mc-hero" },
            h("h2", null, p.name),
            h("span", { className: "mc-badge" }, p.status || "active")
          ),
          p.summary ? h("p", { className: "mc-muted" }, p.summary) : null,
          h("h3", null, "Milestones (" + milestones.filter(function (m) { return m.done; }).length + "/" + milestones.length + ")"),
          milestones.length
            ? h("ul", { className: "mc-mono" },
                milestones.map(function (m) {
                  return h("li", { key: m.id }, (m.done ? "[x] " : "[ ] ") + m.title + (m.due ? " — " + m.due : ""));
                })
              )
            : h("p", { className: "mc-muted" }, "No milestones yet."),
          h("h3", null, "Decisions (" + decisions.length + ")"),
          decisions.length
            ? h("ul", { className: "mc-mono" },
                decisions.map(function (d) {
                  return h("li", { key: d.id }, d.text + (d.rationale ? " — " + d.rationale : ""));
                })
              )
            : h("p", { className: "mc-muted" }, "No decisions yet.")
        );
      })
    );
  }

  function Page() {
    const [tab, setTab] = useState("overview");
    const tabs = [
      ["overview", "Overview"],
      ["memories", "Memories"],
      ["search", "Search"],
      ["history", "History"],
      ["activity", "Activity"],
      ["health", "Health"],
      ["projects", "Projects"]
    ];
    return h("div", { className: "mc-page" },
      h("div", { className: "mc-tabs" },
        tabs.map(function (entry) {
          return h("button", {
            key: entry[0],
            className: "mc-tab" + (tab === entry[0] ? " is-active" : ""),
            onClick: function () { setTab(entry[0]); }
          }, entry[1]);
        })
      ),
      tab === "overview" ? h(Overview) : null,
      tab === "memories" ? h(Memories) : null,
      tab === "search" ? h(Search) : null,
      tab === "history" ? h(History) : null,
      tab === "activity" ? h(Activity) : null,
      tab === "health" ? h(Health) : null,
      tab === "projects" ? h(Projects) : null
    );
  }

  window.__HERMES_PLUGINS__.register("memory_center", Page);
})();