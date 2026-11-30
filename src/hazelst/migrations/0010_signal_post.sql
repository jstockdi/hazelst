-- One row per message posted to the Signal group (J46, agent-runs.md "Signal post").
-- `unknown` is final: the message may have been delivered, so it is never retried.
CREATE TABLE signal_post (
  id INTEGER PRIMARY KEY,
  for_date DATE NOT NULL,
  edition TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('morning', 'afternoon')),
  report_version INTEGER NOT NULL,
  text TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'unknown')),
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at TEXT NOT NULL,
  next_attempt_at TEXT,
  sent_at TEXT,
  UNIQUE (for_date, kind),
  UNIQUE (for_date, edition)
);
