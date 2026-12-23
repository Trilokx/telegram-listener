"""Additive DuckDB schema migrations for the intel pipeline."""

from __future__ import annotations


def migrate(conn) -> None:
    """Create new objects without rebuilding or deleting existing data."""
    conn.execute("CREATE SEQUENCE IF NOT EXISTS msg_id_seq START 1")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id BIGINT DEFAULT NEXTVAL('msg_id_seq'),
            source_id VARCHAR,
            source_name VARCHAR,
            group_name VARCHAR,
            type VARCHAR,
            raw_text VARCHAR,
            message_hash VARCHAR,
            processed BOOLEAN DEFAULT FALSE,
            llm_summary VARCHAR,
            llm_tags VARCHAR,
            llm_verdict VARCHAR,
            llm_confidence VARCHAR,
            llm_processed_at TIMESTAMP,
            received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    try:
        conn.execute(
            "ALTER TABLE messages ALTER COLUMN id SET DEFAULT NEXTVAL('msg_id_seq')"
        )
    except Exception:
        pass

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS briefings (
            id BIGINT, group_name VARCHAR, summary VARCHAR,
            signals VARCHAR, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS channels (
            channel_id BIGINT PRIMARY KEY, name VARCHAR,
            group_name VARCHAR, channel_type VARCHAR,
            filter_json VARCHAR, added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS dedup_log (
            signal_hash VARCHAR, source_id VARCHAR,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(signal_hash, source_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id VARCHAR,
            step VARCHAR,
            status VARCHAR DEFAULT 'pending',
            cursor BIGINT DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(run_id, step)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS message_steps (
            msg_id BIGINT,
            step VARCHAR,
            run_id VARCHAR,
            completed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(msg_id, step)
        )
        """
    )

    # DuckDB did not support ADD COLUMN IF NOT EXISTS in every version used by
    # this service, so inspect the catalog before applying additive columns.
    message_columns = {
        row[0]
        for row in conn.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_name = 'messages'
            """
        ).fetchall()
    }
    for name, column_type in (
        ("hype", "INTEGER"),
        ("facts", "INTEGER"),
        ("signal", "INTEGER"),
        ("hfs_at", "TIMESTAMP"),
        ("url", "VARCHAR"),
        ("published_at", "TIMESTAMP"),
        ("low_priority", "BOOLEAN"),
    ):
        if name not in message_columns:
            conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {column_type}")

    conn.execute("CREATE SEQUENCE IF NOT EXISTS story_id_seq START 1")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stories (
            id BIGINT DEFAULT NEXTVAL('story_id_seq') PRIMARY KEY,
            key VARCHAR,
            first_seen TIMESTAMP,
            last_seen TIMESTAMP,
            n_coverage BIGINT DEFAULT 1
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS story_events (
            story_id BIGINT,
            msg_id BIGINT PRIMARY KEY,
            kind VARCHAR CHECK (kind IN ('coverage', 'update', 'new')),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feedback (
            msg_id BIGINT,
            story_id BIGINT,
            vote VARCHAR CHECK (vote IN ('up', 'down')),
            ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_weights (
            source_id VARCHAR PRIMARY KEY,
            weight DOUBLE DEFAULT 1.0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute("CREATE SEQUENCE IF NOT EXISTS llm_usage_id_seq START 1")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS llm_usage (
            id BIGINT DEFAULT NEXTVAL('llm_usage_id_seq') PRIMARY KEY,
            request_key VARCHAR UNIQUE,
            purpose VARCHAR,
            model VARCHAR,
            prompt_tokens BIGINT DEFAULT 0,
            completion_tokens BIGINT DEFAULT 0,
            cost_usd DOUBLE DEFAULT 0,
            status VARCHAR,
            response_text VARCHAR,
            created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    # News hub. Columns that get updated are never indexed (see the note below).
    for table in (
        """source_state (source_id VARCHAR PRIMARY KEY, name VARCHAR, kind VARCHAR,
            url VARCHAR, group_name VARCHAR, enabled BOOLEAN, added_by VARCHAR, spec VARCHAR,
            last_attempt TIMESTAMP, last_success TIMESTAMP, last_item TIMESTAMP,
            last_error VARCHAR, failures INTEGER, next_due TIMESTAMP)""",
        """polymarket_events (event_id VARCHAR PRIMARY KEY, title VARCHAR, category VARCHAR,
            volume24h DOUBLE, price DOUBLE, change24h DOUBLE, low_priority BOOLEAN,
            url VARCHAR, updated_at TIMESTAMP, question VARCHAR)""",
        """story_posts (story_id BIGINT PRIMARY KEY, topic VARCHAR, chat_message_id BIGINT,
            content_hash VARCHAR, posted_at TIMESTAMP, updated_at TIMESTAMP)""",
        """newsletters (day VARCHAR PRIMARY KEY, sent_at TIMESTAMP, chat_message_id BIGINT,
            mode VARCHAR, body VARCHAR, story_ids VARCHAR)""",
        """editor_picks (day VARCHAR, variant VARCHAR, points VARCHAR, created_at TIMESTAMP,
            PRIMARY KEY (day, variant))""",
        "mutes (story_id BIGINT PRIMARY KEY, subject VARCHAR, until TIMESTAMP)",
        "investigations (story_id BIGINT PRIMARY KEY, requested_at TIMESTAMP)",
        """alert_log (story_id BIGINT, rule VARCHAR, decision VARCHAR, reason VARCHAR,
            delivery VARCHAR, headline VARCHAR, at TIMESTAMP)""",
        "hub_state (key VARCHAR PRIMARY KEY, value VARCHAR)",
        """alpha_state (source VARCHAR PRIMARY KEY, state VARCHAR, next_due TIMESTAMP,
            failures INTEGER, last_error VARCHAR, last_success TIMESTAMP)""",
        "agenda (key VARCHAR PRIMARY KEY, at TIMESTAMP, title VARCHAR, forecast VARCHAR, "
        "previous VARCHAR, source VARCHAR)",
    ):
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table}")

    # Signals with the price when seen and later, next to a benchmark.
    prices = ", ".join(
        f"{kind}_{label} DOUBLE" for kind in ("price", "bench") for label in ("0", "1h", "24h", "7d")
    )
    conn.execute("CREATE SEQUENCE IF NOT EXISTS alpha_id_seq START 1")
    conn.execute(
        f"""CREATE TABLE IF NOT EXISTS alpha_signals (
            id BIGINT PRIMARY KEY DEFAULT NEXTVAL('alpha_id_seq'), key VARCHAR UNIQUE,
            kind VARCHAR, data VARCHAR, url VARCHAR, happened_at TIMESTAMP, seen_at TIMESTAMP,
            certainty VARCHAR, asset VARCHAR, score DOUBLE, hard BOOLEAN, source VARCHAR,
            posted_at TIMESTAMP, backlog BOOLEAN, {prices})"""
    )

    for index in (
        "idx_msg_source ON messages(source_id)",
        "idx_msg_group ON messages(group_name)",
        "idx_msg_processed ON messages(processed)",
        "idx_msg_received ON messages(received_at)",
        "idx_story_events_story ON story_events(story_id)",
        "idx_llm_usage_created ON llm_usage(created_at)",
    ):
        try:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index}")
        except Exception:
            pass
    # DuckDB 1.1.x: index on an updated column + PK => false duplicate-key
    for idx in ("idx_runs_status", "idx_story_last_seen"):
        conn.execute(f"DROP INDEX IF EXISTS {idx}")
    conn.commit()
