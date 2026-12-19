import os
import re
import hmac
import hashlib
import secrets
import sqlite3
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

DB_NAME = "watchlog.db"

try:
    import psycopg
    from psycopg.rows import dict_row
    _PG_DRIVER = "psycopg"
except ImportError:
    psycopg = None
    dict_row = None
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor
        _PG_DRIVER = "psycopg2"
    except ImportError:
        psycopg2 = None
        RealDictCursor = None
        _PG_DRIVER = None


def get_database_url() -> str:
    url = (os.getenv("DATABASE_URL") or "").strip()
    if not url:
        try:
            import streamlit as st
            if "DATABASE_URL" in st.secrets:
                url = str(st.secrets["DATABASE_URL"]).strip()
        except Exception:
            pass
    if not url:
        return ""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query))
    if "sslmode" not in query:
        query["sslmode"] = "require"
    return urlunparse(parsed._replace(query=urlencode(query)))


def is_postgres() -> bool:
    return bool(get_database_url())


def _adapt_sql(sql: str) -> str:
    if not is_postgres():
        return sql
    sql = re.sub(r"\bPRAGMA\s+foreign_keys\s*=\s*ON\s*;?", "", sql, flags=re.IGNORECASE)
    sql = sql.replace("?", "%s")
    sql = re.sub(r"\bCOLLATE\s+NOCASE\b", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "BIGSERIAL PRIMARY KEY", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bWHEN\s+%s\s*=\s*1\b", "WHEN %s = TRUE", sql)
    return sql


class _PgCursorWrapper:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        row = self._cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        rows = self._cur.fetchall()
        return [dict(r) for r in rows]

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def lastrowid(self):
        return getattr(self._cur, "lastrowid", None)


class _PgConnWrapper:
    def __init__(self, raw_conn, driver: str):
        self._conn = raw_conn
        self._driver = driver

    def _cursor(self):
        if self._driver == "psycopg":
            return self._conn.cursor(row_factory=dict_row)
        return self._conn.cursor(cursor_factory=RealDictCursor)

    def execute(self, sql: str, params=()):
        adapted = _adapt_sql(sql)
        cur = self._cursor()
        cur.execute(adapted, params or ())
        return _PgCursorWrapper(cur)

    def executescript(self, script: str):
        statements = [s.strip() for s in script.split(";") if s.strip()]
        for stmt in statements:
            self.execute(stmt)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def get_connection():
    url = get_database_url()
    if url:
        if _PG_DRIVER == "psycopg":
            raw = psycopg.connect(url, autocommit=False)
            return _PgConnWrapper(raw, "psycopg")
        if _PG_DRIVER == "psycopg2":
            raw = psycopg2.connect(url)
            return _PgConnWrapper(raw, "psycopg2")
        raise RuntimeError("DATABASE_URL is set, but psycopg/psycopg2 is not installed.")

    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _insert_returning_id(conn, sql: str, params=()):
    if is_postgres():
        pg_sql = _adapt_sql(sql).rstrip().rstrip(";") + " RETURNING id"
        row = conn.execute(pg_sql, params).fetchone()
        return row["id"] if row else None
    conn.execute(sql, params)
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def _hash_password(password: str, salt: str = None):
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        100_000,
    ).hex()
    return digest, salt


def _verify_password(password: str, stored_hash: str, salt: str) -> bool:
    if not password or not stored_hash or not salt:
        return False
    digest, _ = _hash_password(password, salt)
    return hmac.compare_digest(digest, stored_hash)


def initialize_database():
    conn = get_connection()
    pg = is_postgres()

    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ts = "TIMESTAMPTZ DEFAULT NOW()" if pg else "TIMESTAMP DEFAULT CURRENT_TIMESTAMP"

    conn.executescript(f"""
    CREATE TABLE IF NOT EXISTS movies (
        id {pk},
        title TEXT NOT NULL,
        release_year INTEGER,
        genre TEXT,
        country TEXT,
        runtime INTEGER,
        synopsis TEXT,
        poster TEXT,
        status TEXT DEFAULT 'Plan to Watch',
        rating REAL DEFAULT 0,
        created_at {ts},
        completed_at TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS series (
        id {pk},
        title TEXT NOT NULL,
        release_year INTEGER,
        genre TEXT,
        country TEXT,
        synopsis TEXT,
        poster TEXT,
        total_seasons INTEGER DEFAULT 1,
        total_episodes INTEGER DEFAULT 0,
        status TEXT DEFAULT 'Plan to Watch',
        rating REAL DEFAULT 0,
        created_at {ts},
        watched_episodes INTEGER DEFAULT 0,
        completed_at TIMESTAMP,
        episode_runtime INTEGER DEFAULT 40,
        total_minutes INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS collections (
        id {pk},
        name TEXT NOT NULL,
        description TEXT,
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS collection_items (
        id {pk},
        collection_id BIGINT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        created_at {ts},
        UNIQUE(collection_id, media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS seasons (
        id {pk},
        series_id BIGINT NOT NULL REFERENCES series(id) ON DELETE CASCADE,
        season_number INTEGER NOT NULL,
        title TEXT,
        created_at {ts},
        UNIQUE(series_id, season_number)
    );

    CREATE TABLE IF NOT EXISTS episodes (
        id {pk},
        season_id BIGINT NOT NULL REFERENCES seasons(id) ON DELETE CASCADE,
        episode_number INTEGER NOT NULL,
        title TEXT,
        synopsis TEXT,
        watched INTEGER DEFAULT 0,
        watched_at TIMESTAMP,
        created_at {ts},
        UNIQUE(season_id, episode_number)
    );

    CREATE TABLE IF NOT EXISTS favorites (
        id {pk},
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        created_at {ts},
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS reviews (
        id {pk},
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        review_title TEXT,
        review_text TEXT,
        rating REAL DEFAULT 0,
        watched_on DATE,
        created_at {ts},
        updated_at {ts},
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS watchlist_details (
        id {pk},
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        priority TEXT DEFAULT 'Normal',
        target_date DATE,
        note TEXT,
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS watch_events (
        id {pk},
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        event_type TEXT NOT NULL,
        event_date DATE DEFAULT CURRENT_DATE,
        note TEXT,
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS viewing_progress (
        id {pk},
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        current_minute INTEGER NOT NULL DEFAULT 0,
        total_minutes INTEGER NOT NULL DEFAULT 0,
        updated_at {ts},
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS watch_sessions (
        id {pk},
        media_type TEXT NOT NULL,
        media_id BIGINT NOT NULL,
        mood TEXT NOT NULL,
        available_minutes INTEGER DEFAULT 120,
        audience TEXT DEFAULT 'Solo',
        match_score INTEGER DEFAULT 0,
        feedback TEXT DEFAULT 'Pending',
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS social_users (
        id {pk},
        username TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        password_salt TEXT NOT NULL,
        bio TEXT DEFAULT '',
        is_private INTEGER DEFAULT 0,
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS social_follows (
        id {pk},
        follower_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        following_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        status TEXT NOT NULL DEFAULT 'accepted',
        created_at {ts},
        UNIQUE(follower_id, following_id),
        CHECK(follower_id <> following_id)
    );

    CREATE TABLE IF NOT EXISTS social_posts (
        id {pk},
        user_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        media_type TEXT NOT NULL DEFAULT 'Movie',
        review_text TEXT NOT NULL DEFAULT '',
        rating REAL DEFAULT 0,
        spoiler INTEGER DEFAULT 0,
        visibility TEXT NOT NULL DEFAULT 'public',
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS social_likes (
        id {pk},
        post_id BIGINT NOT NULL REFERENCES social_posts(id) ON DELETE CASCADE,
        user_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        created_at {ts},
        UNIQUE(post_id, user_id)
    );

    CREATE TABLE IF NOT EXISTS social_comments (
        id {pk},
        post_id BIGINT NOT NULL REFERENCES social_posts(id) ON DELETE CASCADE,
        user_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        comment_text TEXT NOT NULL,
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS social_watchlists (
        id {pk},
        user_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        description TEXT DEFAULT '',
        visibility TEXT NOT NULL DEFAULT 'public',
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS social_watchlist_items (
        id {pk},
        watchlist_id BIGINT NOT NULL REFERENCES social_watchlists(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        media_type TEXT NOT NULL DEFAULT 'Movie',
        release_year INTEGER,
        note TEXT DEFAULT '',
        created_at {ts}
    );

    CREATE TABLE IF NOT EXISTS social_blocks (
        blocker_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        blocked_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        created_at {ts},
        PRIMARY KEY(blocker_id, blocked_id),
        CHECK(blocker_id <> blocked_id)
    );

    CREATE TABLE IF NOT EXISTS social_reports (
        id {pk},
        reporter_id BIGINT NOT NULL REFERENCES social_users(id) ON DELETE CASCADE,
        post_id BIGINT REFERENCES social_posts(id) ON DELETE SET NULL,
        reason TEXT NOT NULL,
        details TEXT DEFAULT '',
        created_at {ts}
    );
    """)

    if pg:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_social_users_username_lower "
            "ON social_users (LOWER(username))"
        )
        conn.execute("ALTER TABLE movies ADD COLUMN IF NOT EXISTS completed_at TIMESTAMP")
        conn.execute("ALTER TABLE series ADD COLUMN IF NOT EXISTS watched_episodes INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE series ADD COLUMN IF NOT EXISTS completed_at TIMESTAMP")
        conn.execute("ALTER TABLE series ADD COLUMN IF NOT EXISTS episode_runtime INTEGER DEFAULT 40")
        conn.execute("ALTER TABLE series ADD COLUMN IF NOT EXISTS total_minutes INTEGER DEFAULT 0")
    else:
        upgrades = {
            "movies": {"completed_at": "TIMESTAMP"},
            "series": {
                "watched_episodes": "INTEGER DEFAULT 0",
                "completed_at": "TIMESTAMP",
                "episode_runtime": "INTEGER DEFAULT 40",
                "total_minutes": "INTEGER DEFAULT 0",
            },
        }
        for table, columns in upgrades.items():
            existing = {
                row["name"]
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            for column, definition in columns.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                    if table == "series" and column == "total_minutes":
                        conn.execute(
                            "UPDATE series SET total_minutes = COALESCE(watched_episodes, 0) * COALESCE(episode_runtime, 40)"
                        )

    conn.commit()
    conn.close()


# =========================
# GENERAL HELPERS
# =========================

def media_exists(media_type, media_id, conn=None):
    own = conn is None
    if own:
        conn = get_connection()
    if media_type not in ("Movie", "Series"):
        if own:
            conn.close()
        return False
    table = "movies" if media_type == "Movie" else "series"
    result = conn.execute(f"SELECT id FROM {table} WHERE id=?", (media_id,)).fetchone()
    if own:
        conn.close()
    return result is not None


def get_media(media_type, media_id):
    if media_type not in ("Movie", "Series"):
        return None
    table = "movies" if media_type == "Movie" else "series"
    conn = get_connection()
    result = conn.execute(f"SELECT * FROM {table} WHERE id=?", (media_id,)).fetchone()
    conn.close()
    return result


def add_watch_event(media_type, media_id, event_type, event_date=None, note=""):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO watch_events (media_type, media_id, event_type, event_date, note)
        VALUES (?, ?, ?, COALESCE(?, CURRENT_DATE), ?)
        """,
        (media_type, media_id, event_type, event_date, note),
    )
    conn.commit()
    conn.close()
    return True


def get_watch_events():
    conn = get_connection()
    result = conn.execute(
        """
        SELECT
            e.*,
            CASE WHEN e.media_type='Movie' THEN m.title ELSE s.title END AS title,
            CASE WHEN e.media_type='Movie' THEN m.poster ELSE s.poster END AS poster
        FROM watch_events e
        LEFT JOIN movies m ON e.media_type='Movie' AND e.media_id=m.id
        LEFT JOIN series s ON e.media_type='Series' AND e.media_id=s.id
        ORDER BY e.event_date DESC, e.id DESC
        """
    ).fetchall()
    conn.close()
    return result


def get_viewing_progress(media_type, media_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM viewing_progress WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def save_viewing_progress(media_type, media_id, current_minute, total_minutes):
    if media_type not in ("Movie", "Series"):
        return False
    current_minute = max(0, int(current_minute or 0))
    total_minutes = max(0, int(total_minutes or 0))
    if total_minutes:
        current_minute = min(current_minute, total_minutes)
    conn = get_connection()
    if is_postgres():
        conn.execute(
            """
            INSERT INTO viewing_progress
                (media_type, media_id, current_minute, total_minutes, updated_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT(media_type, media_id) DO UPDATE SET
                current_minute=EXCLUDED.current_minute,
                total_minutes=EXCLUDED.total_minutes,
                updated_at=NOW()
            """,
            (media_type, media_id, current_minute, total_minutes),
        )
    else:
        conn.execute(
            """
            INSERT INTO viewing_progress
                (media_type, media_id, current_minute, total_minutes, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(media_type, media_id) DO UPDATE SET
                current_minute=excluded.current_minute,
                total_minutes=excluded.total_minutes,
                updated_at=CURRENT_TIMESTAMP
            """,
            (media_type, media_id, current_minute, total_minutes),
        )
    conn.commit()
    conn.close()
    return True


def delete_viewing_progress(media_type, media_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM viewing_progress WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    )
    conn.commit()
    conn.close()


def get_calendar_events(year=None, month=None):
    conn = get_connection()
    ep_title = (
        "COALESCE(e.title, 'Episode ' || CAST(e.episode_number AS TEXT))"
        if is_postgres()
        else "COALESCE(e.title, 'Episode ' || e.episode_number)"
    )
    query = f"""
        SELECT 'Movie' AS media_type, id AS media_id, title, completed_at AS event_date, 'Movie Completed' AS event_type
        FROM movies WHERE completed_at IS NOT NULL
        UNION ALL
        SELECT 'Series' AS media_type, id AS media_id, title, completed_at AS event_date, 'Series Completed' AS event_type
        FROM series WHERE completed_at IS NOT NULL
        UNION ALL
        SELECT 'Episode' AS media_type, e.id AS media_id, {ep_title} AS title, e.watched_at AS event_date, 'Episode Watched' AS event_type
        FROM episodes e WHERE e.watched=1 AND e.watched_at IS NOT NULL
        ORDER BY event_date DESC
    """
    rows = conn.execute(query).fetchall()
    conn.close()

    result = []
    for row in rows:
        value = dict(row)
        date_value = str(value["event_date"])[:10]
        if year and not date_value.startswith(str(year)):
            continue
        if month:
            try:
                if int(date_value[5:7]) != int(month):
                    continue
            except (ValueError, IndexError):
                continue
        result.append(value)
    return result


# =========================
# MOVIES
# =========================

def add_movie(title, year, genre, country, runtime, synopsis, poster, status, rating):
    conn = get_connection()
    now_expr = "NOW()" if is_postgres() else "CURRENT_TIMESTAMP"
    movie_id = _insert_returning_id(
        conn,
        f"""
        INSERT INTO movies
        (title, release_year, genre, country, runtime, synopsis, poster, status, rating, completed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ?='Completed' THEN {now_expr} ELSE NULL END)
        """,
        (title, year, genre, country, runtime, synopsis, poster, status, rating, status),
    )
    if status == "Completed" and movie_id is not None:
        conn.execute(
            "INSERT INTO watch_events (media_type, media_id, event_type) VALUES ('Movie', ?, 'Movie Completed')",
            (movie_id,),
        )
    conn.commit()
    conn.close()


def get_movies():
    conn = get_connection()
    result = conn.execute("SELECT * FROM movies ORDER BY created_at DESC").fetchall()
    conn.close()
    return result


def update_movie(movie_id, title, year, genre, country, runtime, synopsis, poster, status, rating):
    conn = get_connection()
    now_expr = "NOW()" if is_postgres() else "CURRENT_TIMESTAMP"
    old = conn.execute("SELECT status FROM movies WHERE id=?", (movie_id,)).fetchone()
    conn.execute(
        f"""
        UPDATE movies
        SET title=?, release_year=?, genre=?, country=?, runtime=?, synopsis=?, poster=?, status=?, rating=?,
            completed_at=CASE WHEN ?='Completed' THEN COALESCE(completed_at, {now_expr}) ELSE NULL END
        WHERE id=?
        """,
        (title, year, genre, country, runtime, synopsis, poster, status, rating, status, movie_id),
    )
    if status == "Completed" and old and old["status"] != "Completed":
        conn.execute(
            "INSERT INTO watch_events (media_type, media_id, event_type) VALUES ('Movie', ?, 'Movie Completed')",
            (movie_id,),
        )
    conn.commit()
    conn.close()


def delete_movie(movie_id):
    conn = get_connection()
    for table in (
        "collection_items",
        "favorites",
        "reviews",
        "watchlist_details",
        "watch_events",
        "viewing_progress",
        "watch_sessions",
    ):
        conn.execute(
            f"DELETE FROM {table} WHERE media_type='Movie' AND media_id=?",
            (movie_id,),
        )
    conn.execute("DELETE FROM movies WHERE id=?", (movie_id,))
    conn.commit()
    conn.close()


# =========================
# SERIES
# =========================

def add_series(
    title, year, genre, country, synopsis, poster,
    total_seasons, total_episodes, watched_episodes, status, rating, total_minutes=0
):
    conn = get_connection()
    now_expr = "NOW()" if is_postgres() else "CURRENT_TIMESTAMP"
    series_id = _insert_returning_id(
        conn,
        f"""
        INSERT INTO series
        (title, release_year, genre, country, synopsis, poster,
         total_seasons, total_episodes, watched_episodes, status, rating, completed_at, total_minutes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ?='Completed' THEN {now_expr} ELSE NULL END, ?)
        """,
        (
            title, year, genre, country, synopsis, poster,
            total_seasons, total_episodes, watched_episodes, status, rating, status, total_minutes,
        ),
    )
    if status == "Completed" and series_id is not None:
        conn.execute(
            "INSERT INTO watch_events (media_type, media_id, event_type) VALUES ('Series', ?, 'Series Completed')",
            (series_id,),
        )
    conn.commit()
    conn.close()


def get_series():
    conn = get_connection()
    result = conn.execute("SELECT * FROM series ORDER BY created_at DESC").fetchall()
    conn.close()
    return result


def update_series(
    series_id, title, year, genre, country, synopsis, poster,
    total_seasons, total_episodes, watched_episodes, status, rating, total_minutes=0
):
    conn = get_connection()
    now_expr = "NOW()" if is_postgres() else "CURRENT_TIMESTAMP"
    old = conn.execute("SELECT status FROM series WHERE id=?", (series_id,)).fetchone()
    detailed = conn.execute(
        "SELECT COUNT(*) AS total FROM seasons WHERE series_id=?",
        (series_id,),
    ).fetchone()["total"]
    if detailed:
        totals = _get_series_episode_totals(conn, series_id)
        total_seasons = totals["total_seasons"]
        total_episodes = totals["total_episodes"]
        watched_episodes = totals["watched_episodes"]
    conn.execute(
        f"""
        UPDATE series
        SET title=?, release_year=?, genre=?, country=?, synopsis=?, poster=?,
            total_seasons=?, total_episodes=?, watched_episodes=?, status=?, rating=?, total_minutes=?,
            completed_at=CASE WHEN ?='Completed' THEN COALESCE(completed_at, {now_expr}) ELSE NULL END
        WHERE id=?
        """,
        (
            title, year, genre, country, synopsis, poster,
            total_seasons, total_episodes, watched_episodes, status, rating, total_minutes, status, series_id,
        ),
    )
    if status == "Completed" and old and old["status"] != "Completed":
        conn.execute(
            "INSERT INTO watch_events (media_type, media_id, event_type) VALUES ('Series', ?, 'Series Completed')",
            (series_id,),
        )
    conn.commit()
    conn.close()


def delete_series(series_id):
    conn = get_connection()
    for table in (
        "collection_items",
        "favorites",
        "reviews",
        "watchlist_details",
        "watch_events",
        "viewing_progress",
        "watch_sessions",
    ):
        conn.execute(
            f"DELETE FROM {table} WHERE media_type='Series' AND media_id=?",
            (series_id,),
        )
    conn.execute("DELETE FROM series WHERE id=?", (series_id,))
    conn.commit()
    conn.close()


# =========================
# SEASONS & EPISODES
# =========================

def add_season(series_id, season_number, title=""):
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO seasons (series_id, season_number, title) VALUES (?, ?, ?)",
            (series_id, season_number, title),
        )
        conn.commit()
        sync_series_totals(series_id, conn)
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def get_seasons(series_id):
    conn = get_connection()
    result = conn.execute(
        """
        SELECT s.*, COUNT(e.id) AS total_episodes, COALESCE(SUM(e.watched), 0) AS watched_episodes
        FROM seasons s
        LEFT JOIN episodes e ON e.season_id=s.id
        WHERE s.series_id=?
        GROUP BY s.id
        ORDER BY s.season_number
        """,
        (series_id,),
    ).fetchall()
    conn.close()
    return result


def update_season(season_id, season_number, title=""):
    conn = get_connection()
    season = conn.execute("SELECT series_id FROM seasons WHERE id=?", (season_id,)).fetchone()
    if not season:
        conn.close()
        return False
    try:
        conn.execute(
            "UPDATE seasons SET season_number=?, title=? WHERE id=?",
            (season_number, title, season_id),
        )
        conn.commit()
        sync_series_totals(season["series_id"], conn)
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def delete_season(season_id):
    conn = get_connection()
    season = conn.execute("SELECT series_id FROM seasons WHERE id=?", (season_id,)).fetchone()
    if season:
        series_id = season["series_id"]
        conn.execute("DELETE FROM seasons WHERE id=?", (season_id,))
        conn.commit()
        remaining = conn.execute(
            "SELECT COUNT(*) AS cnt FROM seasons WHERE series_id=?",
            (series_id,),
        ).fetchone()["cnt"]
        if remaining:
            sync_series_totals(series_id, conn)
        else:
            conn.execute(
                "UPDATE series SET total_seasons=0, total_episodes=0, watched_episodes=0 WHERE id=?",
                (series_id,),
            )
            conn.commit()
    conn.close()


def add_episode(season_id, episode_number, title="", synopsis=""):
    conn = get_connection()
    season = conn.execute("SELECT series_id FROM seasons WHERE id=?", (season_id,)).fetchone()
    if not season:
        conn.close()
        return False
    try:
        conn.execute(
            "INSERT INTO episodes (season_id, episode_number, title, synopsis) VALUES (?, ?, ?, ?)",
            (season_id, episode_number, title, synopsis),
        )
        conn.commit()
        sync_series_totals(season["series_id"], conn)
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def get_episodes(season_id):
    conn = get_connection()
    result = conn.execute(
        "SELECT * FROM episodes WHERE season_id=? ORDER BY episode_number",
        (season_id,),
    ).fetchall()
    conn.close()
    return result


def update_episode(episode_id, episode_number, title="", synopsis=""):
    conn = get_connection()
    episode = conn.execute(
        "SELECT s.series_id FROM episodes e JOIN seasons s ON s.id=e.season_id WHERE e.id=?",
        (episode_id,),
    ).fetchone()
    if not episode:
        conn.close()
        return False
    try:
        conn.execute(
            "UPDATE episodes SET episode_number=?, title=?, synopsis=? WHERE id=?",
            (episode_number, title, synopsis, episode_id),
        )
        conn.commit()
        sync_series_totals(episode["series_id"], conn)
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def set_episode_watched(episode_id, watched):
    conn = get_connection()
    episode = conn.execute(
        "SELECT s.series_id, e.watched FROM episodes e JOIN seasons s ON s.id=e.season_id WHERE e.id=?",
        (episode_id,),
    ).fetchone()
    if not episode:
        conn.close()
        return

    w_int = int(bool(watched))
    if is_postgres():
        conn.execute(
            """
            UPDATE episodes
            SET watched=%s,
                watched_at=CASE WHEN %s=1 THEN COALESCE(watched_at, NOW()) ELSE NULL END
            WHERE id=%s
            """,
            (w_int, w_int, episode_id),
        )
    else:
        conn.execute(
            """
            UPDATE episodes
            SET watched=?,
                watched_at=CASE WHEN ?=1 THEN COALESCE(watched_at, CURRENT_TIMESTAMP) ELSE NULL END
            WHERE id=?
            """,
            (w_int, w_int, episode_id),
        )
    conn.commit()

    if watched and not episode["watched"]:
        conn.execute(
            "INSERT INTO watch_events (media_type, media_id, event_type) VALUES ('Episode', ?, 'Episode Watched')",
            (episode_id,),
        )
        conn.commit()

    sync_series_totals(episode["series_id"], conn)
    conn.close()


def delete_episode(episode_id):
    conn = get_connection()
    episode = conn.execute(
        "SELECT s.series_id FROM episodes e JOIN seasons s ON s.id=e.season_id WHERE e.id=?",
        (episode_id,),
    ).fetchone()
    if episode:
        conn.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
        conn.commit()
        sync_series_totals(episode["series_id"], conn)
    conn.close()


def _get_series_episode_totals(conn, series_id):
    result = conn.execute(
        """
        SELECT
            COUNT(DISTINCT s.id) AS total_seasons,
            COUNT(e.id) AS total_episodes,
            COALESCE(SUM(e.watched), 0) AS watched_episodes
        FROM seasons s
        LEFT JOIN episodes e ON e.season_id=s.id
        WHERE s.series_id=?
        """,
        (series_id,),
    ).fetchone()
    return dict(result)


def get_series_episode_totals(series_id):
    conn = get_connection()
    result = _get_series_episode_totals(conn, series_id)
    conn.close()
    return result


def sync_series_totals(series_id, conn=None):
    own = conn is None
    if own:
        conn = get_connection()
    totals = _get_series_episode_totals(conn, series_id)
    if totals["total_seasons"] > 0:
        total = totals["total_episodes"]
        watched = totals["watched_episodes"]
        completed = total > 0 and watched >= total
        status_sql = "'Completed'" if completed else ("'Currently Watching'" if watched > 0 else "status")
        now_expr = "NOW()" if is_postgres() else "CURRENT_TIMESTAMP"
        conn.execute(
            f"""
            UPDATE series
            SET total_seasons=?, total_episodes=?, watched_episodes=?,
                status={status_sql},
                completed_at=CASE WHEN ?=1 THEN COALESCE(completed_at, {now_expr}) ELSE NULL END
            WHERE id=?
            """,
            (totals["total_seasons"], total, watched, int(completed), series_id),
        )
    conn.commit()
    if own:
        conn.close()


# =========================
# COLLECTIONS
# =========================

def add_collection(name, description=""):
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO collections (name, description) VALUES (?, ?)",
            (name.strip(), description),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def get_collections():
    conn = get_connection()
    result = conn.execute(
        """
        SELECT c.*, COUNT(ci.id) AS total_items
        FROM collections c
        LEFT JOIN collection_items ci ON c.id=ci.collection_id
        GROUP BY c.id
        ORDER BY c.created_at DESC
        """
    ).fetchall()
    conn.close()
    return result


def update_collection(collection_id, name, description):
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE collections SET name=?, description=? WHERE id=?",
            (name.strip(), description, collection_id),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def delete_collection(collection_id):
    conn = get_connection()
    conn.execute("DELETE FROM collection_items WHERE collection_id=?", (collection_id,))
    conn.execute("DELETE FROM collections WHERE id=?", (collection_id,))
    conn.commit()
    conn.close()


def add_item_to_collection(collection_id, media_type, media_id):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    try:
        if is_postgres():
            conn.execute(
                """
                INSERT INTO collection_items (collection_id, media_type, media_id)
                VALUES (%s, %s, %s)
                ON CONFLICT(collection_id, media_type, media_id) DO NOTHING
                """,
                (collection_id, media_type, media_id),
            )
        else:
            conn.execute(
                """
                INSERT OR IGNORE INTO collection_items (collection_id, media_type, media_id)
                VALUES (?, ?, ?)
                """,
                (collection_id, media_type, media_id),
            )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def remove_item_from_collection(collection_id, media_type, media_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM collection_items WHERE collection_id=? AND media_type=? AND media_id=?",
        (collection_id, media_type, media_id),
    )
    conn.commit()
    conn.close()


def get_collection_items(collection_id):
    conn = get_connection()
    result = conn.execute(
        """
        SELECT
            ci.*,
            CASE WHEN ci.media_type='Movie' THEN m.title ELSE s.title END AS title,
            CASE WHEN ci.media_type='Movie' THEN m.poster ELSE s.poster END AS poster,
            CASE WHEN ci.media_type='Movie' THEN m.release_year ELSE s.release_year END AS release_year,
            CASE WHEN ci.media_type='Movie' THEN m.rating ELSE s.rating END AS rating,
            CASE WHEN ci.media_type='Movie' THEN m.status ELSE s.status END AS status
        FROM collection_items ci
        LEFT JOIN movies m ON ci.media_type='Movie' AND ci.media_id=m.id
        LEFT JOIN series s ON ci.media_type='Series' AND ci.media_id=s.id
        WHERE ci.collection_id=?
        ORDER BY ci.created_at DESC
        """,
        (collection_id,),
    ).fetchall()
    conn.close()
    return result


# =========================
# FAVORITES
# =========================

def is_favorite(media_type, media_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT id FROM favorites WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    ).fetchone()
    conn.close()
    return row is not None


def toggle_favorite(media_type, media_id):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    existing = conn.execute(
        "SELECT id FROM favorites WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    ).fetchone()
    if existing:
        conn.execute(
            "DELETE FROM favorites WHERE media_type=? AND media_id=?",
            (media_type, media_id),
        )
        conn.commit()
        conn.close()
        return False
    conn.execute(
        "INSERT INTO favorites (media_type, media_id) VALUES (?, ?)",
        (media_type, media_id),
    )
    conn.commit()
    conn.close()
    return True


def get_favorites():
    conn = get_connection()
    result = conn.execute(
        """
        SELECT
            f.*,
            CASE WHEN f.media_type='Movie' THEN m.title ELSE s.title END AS title,
            CASE WHEN f.media_type='Movie' THEN m.poster ELSE s.poster END AS poster,
            CASE WHEN f.media_type='Movie' THEN m.release_year ELSE s.release_year END AS release_year,
            CASE WHEN f.media_type='Movie' THEN m.rating ELSE s.rating END AS rating,
            CASE WHEN f.media_type='Movie' THEN m.status ELSE s.status END AS status
        FROM favorites f
        LEFT JOIN movies m ON f.media_type='Movie' AND f.media_id=m.id
        LEFT JOIN series s ON f.media_type='Series' AND f.media_id=s.id
        ORDER BY f.created_at DESC
        """
    ).fetchall()
    conn.close()
    return result


# =========================
# REVIEWS
# =========================

def save_review(media_type, media_id, review_title, review_text, rating=0, watched_on=None):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    if is_postgres():
        conn.execute(
            """
            INSERT INTO reviews
                (media_type, media_id, review_title, review_text, rating, watched_on, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT(media_type, media_id) DO UPDATE SET
                review_title=EXCLUDED.review_title,
                review_text=EXCLUDED.review_text,
                rating=EXCLUDED.rating,
                watched_on=EXCLUDED.watched_on,
                updated_at=NOW()
            """,
            (media_type, media_id, review_title, review_text, rating, watched_on),
        )
    else:
        conn.execute(
            """
            INSERT INTO reviews
                (media_type, media_id, review_title, review_text, rating, watched_on, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(media_type, media_id) DO UPDATE SET
                review_title=excluded.review_title,
                review_text=excluded.review_text,
                rating=excluded.rating,
                watched_on=excluded.watched_on,
                updated_at=CURRENT_TIMESTAMP
            """,
            (media_type, media_id, review_title, review_text, rating, watched_on),
        )
    conn.commit()
    conn.close()
    return True


def get_review(media_type, media_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM reviews WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_reviews():
    conn = get_connection()
    result = conn.execute(
        """
        SELECT
            r.*,
            CASE WHEN r.media_type='Movie' THEN m.title ELSE s.title END AS title,
            CASE WHEN r.media_type='Movie' THEN m.poster ELSE s.poster END AS poster
        FROM reviews r
        LEFT JOIN movies m ON r.media_type='Movie' AND r.media_id=m.id
        LEFT JOIN series s ON r.media_type='Series' AND r.media_id=s.id
        ORDER BY r.updated_at DESC
        """
    ).fetchall()
    conn.close()
    return result


def delete_review(media_type, media_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM reviews WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    )
    conn.commit()
    conn.close()


# =========================
# WATCHLIST DETAILS
# =========================

def save_watchlist_detail(media_type, media_id, priority="Normal", target_date=None, note=""):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    if is_postgres():
        conn.execute(
            """
            INSERT INTO watchlist_details (media_type, media_id, priority, target_date, note)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT(media_type, media_id) DO UPDATE SET
                priority=EXCLUDED.priority,
                target_date=EXCLUDED.target_date,
                note=EXCLUDED.note
            """,
            (media_type, media_id, priority, target_date, note),
        )
    else:
        conn.execute(
            """
            INSERT INTO watchlist_details (media_type, media_id, priority, target_date, note)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(media_type, media_id) DO UPDATE SET
                priority=excluded.priority,
                target_date=excluded.target_date,
                note=excluded.note
            """,
            (media_type, media_id, priority, target_date, note),
        )
    conn.commit()
    conn.close()
    return True


def get_watchlist_detail(media_type, media_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM watchlist_details WHERE media_type=? AND media_id=?",
        (media_type, media_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


# =========================
# WATCH SESSIONS
# =========================

def add_watch_session(media_type, media_id, mood, available_minutes=120, audience="Solo", match_score=0, feedback="Pending"):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO watch_sessions
            (media_type, media_id, mood, available_minutes, audience, match_score, feedback)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (media_type, media_id, mood, available_minutes, audience, match_score, feedback),
    )
    conn.commit()
    conn.close()
    return True


def get_watch_sessions():
    conn = get_connection()
    result = conn.execute(
        """
        SELECT
            ws.*,
            CASE WHEN ws.media_type='Movie' THEN m.title ELSE s.title END AS title,
            CASE WHEN ws.media_type='Movie' THEN m.poster ELSE s.poster END AS poster
        FROM watch_sessions ws
        LEFT JOIN movies m ON ws.media_type='Movie' AND ws.media_id=m.id
        LEFT JOIN series s ON ws.media_type='Series' AND ws.media_id=s.id
        ORDER BY ws.created_at DESC
        """
    ).fetchall()
    conn.close()
    return result


# =========================
# SOCIAL AUTH & PROFILES
# =========================

def social_register(username, display_name, password, bio="", is_private=0):
    uname = (username or "").strip()
    dname = (display_name or uname).strip()
    if not uname or not password:
        return (False, "Username dan password wajib diisi.")
    pw_hash, pw_salt = _hash_password(password)
    conn = get_connection()
    try:
        existing = conn.execute(
            "SELECT id FROM social_users WHERE LOWER(username)=LOWER(?) LIMIT 1",
            (uname,),
        ).fetchone()
        if existing:
            return (False, "Username sudah digunakan.")

        user_id = _insert_returning_id(
            conn,
            """
            INSERT INTO social_users (username, display_name, password_hash, password_salt, bio, is_private)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (uname, dname, pw_hash, pw_salt, bio or "", int(bool(is_private))),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id, username, display_name, bio, is_private, created_at FROM social_users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not row:
            return (False, "Gagal memuat akun setelah registrasi.")
        return (True, dict(row))
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        return (False, str(exc) or "Registrasi gagal.")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def social_login(username, password):
    uname = (username or "").strip()
    if not uname or not password:
        return None
    conn = get_connection()
    try:
        if is_postgres():
            row = conn.execute(
                "SELECT * FROM social_users WHERE LOWER(username)=LOWER(%s) LIMIT 1",
                (uname,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM social_users WHERE LOWER(username)=LOWER(?) LIMIT 1",
                (uname,),
            ).fetchone()
        if not row:
            return None
        user = dict(row)
        if not _verify_password(password, user.get("password_hash", ""), user.get("password_salt", "")):
            return None
        user.pop("password_hash", None)
        user.pop("password_salt", None)
        return user
    finally:
        conn.close()


def social_get_user(user_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT id, username, display_name, bio, is_private, created_at FROM social_users WHERE id=?",
        (user_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def social_get_user_by_username(username):
    uname = (username or "").strip()
    if not uname:
        return None
    conn = get_connection()
    row = conn.execute(
        "SELECT id, username, display_name, bio, is_private, created_at FROM social_users WHERE LOWER(username)=LOWER(?)",
        (uname,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def social_update_profile(user_id, display_name, bio="", is_private=0):
    conn = get_connection()
    conn.execute(
        "UPDATE social_users SET display_name=?, bio=?, is_private=? WHERE id=?",
        ((display_name or "").strip(), bio or "", int(bool(is_private)), user_id),
    )
    conn.commit()
    conn.close()
    return True


def social_search_users(query="", limit=25):
    q = f"%{(query or '').strip().lower()}%"
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT id, username, display_name, bio, is_private, created_at
        FROM social_users
        WHERE LOWER(username) LIKE ? OR LOWER(display_name) LIKE ?
        ORDER BY username ASC
        LIMIT ?
        """,
        (q, q, int(limit)),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# =========================
# SOCIAL FOLLOWS / POSTS / LIKES / COMMENTS
# =========================

def social_follow(follower_id, following_id):
    if follower_id == following_id:
        return False
    conn = get_connection()
    try:
        if is_postgres():
            conn.execute(
                """
                INSERT INTO social_follows (follower_id, following_id, status)
                VALUES (%s, %s, 'accepted')
                ON CONFLICT(follower_id, following_id) DO NOTHING
                """,
                (follower_id, following_id),
            )
        else:
            conn.execute(
                """
                INSERT OR IGNORE INTO social_follows (follower_id, following_id, status)
                VALUES (?, ?, 'accepted')
                """,
                (follower_id, following_id),
            )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False
    finally:
        conn.close()


def social_unfollow(follower_id, following_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM social_follows WHERE follower_id=? AND following_id=?",
        (follower_id, following_id),
    )
    conn.commit()
    conn.close()


def social_create_post(user_id, title, media_type="Movie", review_text="", rating=0, spoiler=0, visibility="public"):
    conn = get_connection()
    post_id = _insert_returning_id(
        conn,
        """
        INSERT INTO social_posts (user_id, title, media_type, review_text, rating, spoiler, visibility)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, title, media_type, review_text, rating, int(bool(spoiler)), visibility),
    )
    conn.commit()
    conn.close()
    return post_id


def social_get_feed(limit=50):
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT
            p.*,
            u.username,
            u.display_name,
            (SELECT COUNT(*) FROM social_likes l WHERE l.post_id = p.id) AS like_count,
            (SELECT COUNT(*) FROM social_comments c WHERE c.post_id = p.id) AS comment_count
        FROM social_posts p
        JOIN social_users u ON u.id = p.user_id
        WHERE p.visibility = 'public'
        ORDER BY p.created_at DESC
        LIMIT ?
        """,
        (int(limit),),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def social_toggle_like(post_id, user_id):
    conn = get_connection()
    existing = conn.execute(
        "SELECT id FROM social_likes WHERE post_id=? AND user_id=?",
        (post_id, user_id),
    ).fetchone()
    if existing:
        conn.execute(
            "DELETE FROM social_likes WHERE post_id=? AND user_id=?",
            (post_id, user_id),
        )
        conn.commit()
        conn.close()
        return False
    conn.execute(
        "INSERT INTO social_likes (post_id, user_id) VALUES (?, ?)",
        (post_id, user_id),
    )
    conn.commit()
    conn.close()
    return True


def social_add_comment(post_id, user_id, comment_text):
    text = (comment_text or "").strip()
    if not text:
        return False
    conn = get_connection()
    conn.execute(
        "INSERT INTO social_comments (post_id, user_id, comment_text) VALUES (?, ?, ?)",
        (post_id, user_id, text),
    )
    conn.commit()
    conn.close()
    return True


def social_get_comments(post_id):
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT c.*, u.username, u.display_name
        FROM social_comments c
        JOIN social_users u ON u.id = c.user_id
        WHERE c.post_id=?
        ORDER BY c.created_at ASC
        """,
        (post_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]
