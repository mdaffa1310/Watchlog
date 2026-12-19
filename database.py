import sqlite3
import re

DB_NAME = "watchlog.db"


def get_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize_database():
    conn = get_connection()

    conn.executescript("""
    CREATE TABLE IF NOT EXISTS movies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        release_year INTEGER,
        genre TEXT,
        country TEXT,
        runtime INTEGER,
        synopsis TEXT,
        poster TEXT,
        status TEXT DEFAULT 'Plan to Watch',
        rating REAL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        completed_at TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS series (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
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
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        watched_episodes INTEGER DEFAULT 0,
        completed_at TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS collections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        description TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS collection_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        collection_id INTEGER NOT NULL,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(collection_id) REFERENCES collections(id)
            ON DELETE CASCADE,
        UNIQUE(collection_id, media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS seasons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        series_id INTEGER NOT NULL,
        season_number INTEGER NOT NULL,
        title TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(series_id) REFERENCES series(id)
            ON DELETE CASCADE,
        UNIQUE(series_id, season_number)
    );

    CREATE TABLE IF NOT EXISTS episodes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        season_id INTEGER NOT NULL,
        episode_number INTEGER NOT NULL,
        title TEXT,
        synopsis TEXT,
        watched INTEGER DEFAULT 0,
        watched_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(season_id) REFERENCES seasons(id)
            ON DELETE CASCADE,
        UNIQUE(season_id, episode_number)
    );

    CREATE TABLE IF NOT EXISTS favorites (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        review_title TEXT,
        review_text TEXT,
        rating REAL DEFAULT 0,
        watched_on DATE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS watchlist_details (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        priority TEXT DEFAULT 'Normal',
        target_date DATE,
        note TEXT,
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS watch_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        event_date DATE DEFAULT CURRENT_DATE,
        note TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS viewing_progress (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        current_minute INTEGER NOT NULL DEFAULT 0,
        total_minutes INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(media_type, media_id)
    );

    CREATE TABLE IF NOT EXISTS watch_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        media_type TEXT NOT NULL,
        media_id INTEGER NOT NULL,
        mood TEXT NOT NULL,
        available_minutes INTEGER DEFAULT 120,
        audience TEXT DEFAULT 'Solo',
        match_score INTEGER DEFAULT 0,
        feedback TEXT DEFAULT 'Pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    upgrades = {
        "movies": {
            "completed_at": "TIMESTAMP"
        },
        "series": {
            "watched_episodes": "INTEGER DEFAULT 0",
            "completed_at": "TIMESTAMP",
            "episode_runtime": "INTEGER DEFAULT 40",
            "total_minutes": "INTEGER DEFAULT 0"
        }
    }

    for table, columns in upgrades.items():
        existing = {
            row["name"]
            for row in conn.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
        }

        for column, definition in columns.items():
            if column not in existing:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN "
                    f"{column} {definition}"
                )
                if table == "series" and column == "total_minutes":
                    conn.execute("""
                        UPDATE series
                        SET total_minutes = COALESCE(watched_episodes, 0) *
                            COALESCE(episode_runtime, 40)
                    """)

    conn.executescript("""
    CREATE TABLE IF NOT EXISTS social_users (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT NOT NULL COLLATE NOCASE UNIQUE,
      display_name TEXT NOT NULL, password_hash TEXT NOT NULL,
      password_salt TEXT NOT NULL, bio TEXT DEFAULT '',
      is_private INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS social_follows (
      id INTEGER PRIMARY KEY AUTOINCREMENT, follower_id INTEGER NOT NULL,
      following_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'accepted',
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(follower_id) REFERENCES social_users(id) ON DELETE CASCADE,
      FOREIGN KEY(following_id) REFERENCES social_users(id) ON DELETE CASCADE,
      UNIQUE(follower_id, following_id), CHECK(follower_id <> following_id)
    );
    CREATE TABLE IF NOT EXISTS social_posts (
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
      title TEXT NOT NULL, media_type TEXT NOT NULL DEFAULT 'Movie',
      review_text TEXT NOT NULL DEFAULT '', rating REAL DEFAULT 0,
      spoiler INTEGER DEFAULT 0, visibility TEXT NOT NULL DEFAULT 'public',
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(user_id) REFERENCES social_users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS social_likes (
      id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER NOT NULL,
      user_id INTEGER NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(post_id) REFERENCES social_posts(id) ON DELETE CASCADE,
      FOREIGN KEY(user_id) REFERENCES social_users(id) ON DELETE CASCADE,
      UNIQUE(post_id, user_id)
    );
    CREATE TABLE IF NOT EXISTS social_comments (
      id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER NOT NULL,
      user_id INTEGER NOT NULL, comment_text TEXT NOT NULL,
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(post_id) REFERENCES social_posts(id) ON DELETE CASCADE,
      FOREIGN KEY(user_id) REFERENCES social_users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS social_watchlists (
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
      name TEXT NOT NULL, description TEXT DEFAULT '',
      visibility TEXT NOT NULL DEFAULT 'public',
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(user_id) REFERENCES social_users(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS social_watchlist_items (
      id INTEGER PRIMARY KEY AUTOINCREMENT, watchlist_id INTEGER NOT NULL,
      title TEXT NOT NULL, media_type TEXT NOT NULL DEFAULT 'Movie',
      release_year INTEGER, note TEXT DEFAULT '',
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(watchlist_id) REFERENCES social_watchlists(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS social_blocks (
      blocker_id INTEGER NOT NULL, blocked_id INTEGER NOT NULL,
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(blocker_id, blocked_id),
      FOREIGN KEY(blocker_id) REFERENCES social_users(id) ON DELETE CASCADE,
      FOREIGN KEY(blocked_id) REFERENCES social_users(id) ON DELETE CASCADE,
      CHECK(blocker_id <> blocked_id)
    );
    CREATE TABLE IF NOT EXISTS social_reports (
      id INTEGER PRIMARY KEY AUTOINCREMENT, reporter_id INTEGER NOT NULL,
      post_id INTEGER, reason TEXT NOT NULL, details TEXT DEFAULT '',
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY(reporter_id) REFERENCES social_users(id) ON DELETE CASCADE,
      FOREIGN KEY(post_id) REFERENCES social_posts(id) ON DELETE SET NULL
    );
    """)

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
    result = conn.execute(
        f"SELECT id FROM {table} WHERE id=?",
        (media_id,)
    ).fetchone()

    if own:
        conn.close()

    return result is not None


def get_media(media_type, media_id):
    if media_type not in ("Movie", "Series"):
        return None

    table = "movies" if media_type == "Movie" else "series"
    conn = get_connection()
    result = conn.execute(
        f"SELECT * FROM {table} WHERE id=?",
        (media_id,)
    ).fetchone()
    conn.close()
    return result


def add_watch_event(media_type, media_id, event_type,
                    event_date=None, note=""):
    if not media_exists(media_type, media_id):
        return False

    conn = get_connection()
    conn.execute("""
        INSERT INTO watch_events
        (media_type, media_id, event_type, event_date, note)
        VALUES (?, ?, ?, COALESCE(?, CURRENT_DATE), ?)
    """, (media_type, media_id, event_type, event_date, note))
    conn.commit()
    conn.close()
    return True


def get_watch_events():
    conn = get_connection()
    result = conn.execute("""
        SELECT
            e.*,
            CASE
                WHEN e.media_type='Movie' THEN m.title
                ELSE s.title
            END AS title,
            CASE
                WHEN e.media_type='Movie' THEN m.poster
                ELSE s.poster
            END AS poster
        FROM watch_events e
        LEFT JOIN movies m
            ON e.media_type='Movie' AND e.media_id=m.id
        LEFT JOIN series s
            ON e.media_type='Series' AND e.media_id=s.id
        ORDER BY e.event_date DESC, e.id DESC
    """).fetchall()
    conn.close()
    return result


def get_viewing_progress(media_type, media_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM viewing_progress WHERE media_type=? AND media_id=?",
        (media_type, media_id)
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
    conn.execute("""
        INSERT INTO viewing_progress
            (media_type, media_id, current_minute, total_minutes, updated_at)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(media_type, media_id) DO UPDATE SET
            current_minute=excluded.current_minute,
            total_minutes=excluded.total_minutes,
            updated_at=CURRENT_TIMESTAMP
    """, (media_type, media_id, current_minute, total_minutes))
    conn.commit()
    conn.close()
    return True


def delete_viewing_progress(media_type, media_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM viewing_progress WHERE media_type=? AND media_id=?",
        (media_type, media_id)
    )
    conn.commit()
    conn.close()


def get_calendar_events(year=None, month=None):
    conn = get_connection()

    query = """
        SELECT
            'Movie' AS media_type,
            id AS media_id,
            title,
            completed_at AS event_date,
            'Movie Completed' AS event_type
        FROM movies
        WHERE completed_at IS NOT NULL

        UNION ALL

        SELECT
            'Series' AS media_type,
            id AS media_id,
            title,
            completed_at AS event_date,
            'Series Completed' AS event_type
        FROM series
        WHERE completed_at IS NOT NULL

        UNION ALL

        SELECT
            'Episode' AS media_type,
            e.id AS media_id,
            COALESCE(e.title, 'Episode ' || e.episode_number)
                AS title,
            e.watched_at AS event_date,
            'Episode Watched' AS event_type
        FROM episodes e
        WHERE e.watched=1 AND e.watched_at IS NOT NULL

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

def add_movie(title, year, genre, country, runtime,
              synopsis, poster, status, rating):
    conn = get_connection()
    conn.execute("""
        INSERT INTO movies
        (title, release_year, genre, country, runtime,
         synopsis, poster, status, rating, completed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?,
            CASE WHEN ?='Completed'
            THEN CURRENT_TIMESTAMP ELSE NULL END)
    """, (
        title, year, genre, country, runtime,
        synopsis, poster, status, rating, status
    ))
    conn.commit()
    movie_id = conn.execute(
        "SELECT last_insert_rowid()"
    ).fetchone()[0]

    if status == "Completed":
        conn.execute("""
            INSERT INTO watch_events
            (media_type, media_id, event_type)
            VALUES ('Movie', ?, 'Movie Completed')
        """, (movie_id,))
        conn.commit()

    conn.close()


def get_movies():
    conn = get_connection()
    result = conn.execute(
        "SELECT * FROM movies ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return result


def update_movie(movie_id, title, year, genre, country,
                 runtime, synopsis, poster, status, rating):
    conn = get_connection()

    old = conn.execute(
        "SELECT status FROM movies WHERE id=?",
        (movie_id,)
    ).fetchone()

    conn.execute("""
        UPDATE movies
        SET title=?, release_year=?, genre=?, country=?,
            runtime=?, synopsis=?, poster=?, status=?, rating=?,
            completed_at=CASE
                WHEN ?='Completed'
                THEN COALESCE(completed_at, CURRENT_TIMESTAMP)
                ELSE NULL
            END
        WHERE id=?
    """, (
        title, year, genre, country, runtime,
        synopsis, poster, status, rating, status, movie_id
    ))

    if status == "Completed" and old and old["status"] != "Completed":
        conn.execute("""
            INSERT INTO watch_events
            (media_type, media_id, event_type)
            VALUES ('Movie', ?, 'Movie Completed')
        """, (movie_id,))

    conn.commit()
    conn.close()


def delete_movie(movie_id):
    conn = get_connection()

    for table in ("collection_items", "favorites",
                  "reviews", "watchlist_details", "watch_events",
                  "viewing_progress", "watch_sessions"):
        conn.execute(
            f"DELETE FROM {table} WHERE media_type='Movie' AND media_id=?",
            (movie_id,)
        )

    conn.execute("DELETE FROM movies WHERE id=?", (movie_id,))
    conn.commit()
    conn.close()


# =========================
# SERIES
# =========================

def add_series(title, year, genre, country, synopsis, poster,
               total_seasons, total_episodes,
               watched_episodes, status, rating, total_minutes=0):
    conn = get_connection()
    conn.execute("""
        INSERT INTO series
        (title, release_year, genre, country, synopsis, poster,
         total_seasons, total_episodes, watched_episodes,
         status, rating, completed_at, total_minutes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
            CASE WHEN ?='Completed'
            THEN CURRENT_TIMESTAMP ELSE NULL END, ?)
    """, (
        title, year, genre, country, synopsis, poster,
        total_seasons, total_episodes, watched_episodes,
        status, rating, status, total_minutes
    ))
    conn.commit()
    series_id = conn.execute(
        "SELECT last_insert_rowid()"
    ).fetchone()[0]

    if status == "Completed":
        conn.execute("""
            INSERT INTO watch_events
            (media_type, media_id, event_type)
            VALUES ('Series', ?, 'Series Completed')
        """, (series_id,))
        conn.commit()

    conn.close()


def get_series():
    conn = get_connection()
    result = conn.execute(
        "SELECT * FROM series ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return result


def update_series(series_id, title, year, genre, country,
                  synopsis, poster, total_seasons,
                  total_episodes, watched_episodes, status, rating,
                  total_minutes=0):
    conn = get_connection()

    old = conn.execute(
        "SELECT status FROM series WHERE id=?",
        (series_id,)
    ).fetchone()

    detailed = conn.execute("""
        SELECT COUNT(*) AS total
        FROM seasons WHERE series_id=?
    """, (series_id,)).fetchone()["total"]

    if detailed:
        totals = _get_series_episode_totals(conn, series_id)
        total_seasons = totals["total_seasons"]
        total_episodes = totals["total_episodes"]
        watched_episodes = totals["watched_episodes"]

    conn.execute("""
        UPDATE series
        SET title=?, release_year=?, genre=?, country=?,
            synopsis=?, poster=?, total_seasons=?,
            total_episodes=?, watched_episodes=?,
            status=?, rating=?, total_minutes=?,
            completed_at=CASE
                WHEN ?='Completed'
                THEN COALESCE(completed_at, CURRENT_TIMESTAMP)
                ELSE NULL
            END
        WHERE id=?
    """, (
        title, year, genre, country, synopsis, poster,
        total_seasons, total_episodes, watched_episodes,
        status, rating, total_minutes, status, series_id
    ))

    if status == "Completed" and old and old["status"] != "Completed":
        conn.execute("""
            INSERT INTO watch_events
            (media_type, media_id, event_type)
            VALUES ('Series', ?, 'Series Completed')
        """, (series_id,))

    conn.commit()
    conn.close()


def delete_series(series_id):
    conn = get_connection()

    for table in ("collection_items", "favorites",
                  "reviews", "watchlist_details", "watch_events",
                  "viewing_progress", "watch_sessions"):
        conn.execute(
            f"DELETE FROM {table} WHERE media_type='Series' AND media_id=?",
            (series_id,)
        )

    conn.execute("DELETE FROM series WHERE id=?", (series_id,))
    conn.commit()
    conn.close()


# =========================
# SEASONS
# =========================

def add_season(series_id, season_number, title=""):
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO seasons (series_id, season_number, title)
            VALUES (?, ?, ?)
        """, (series_id, season_number, title))
        conn.commit()
        sync_series_totals(series_id, conn)
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_seasons(series_id):
    conn = get_connection()
    result = conn.execute("""
        SELECT
            s.*,
            COUNT(e.id) AS total_episodes,
            COALESCE(SUM(e.watched), 0) AS watched_episodes
        FROM seasons s
        LEFT JOIN episodes e ON e.season_id=s.id
        WHERE s.series_id=?
        GROUP BY s.id
        ORDER BY s.season_number
    """, (series_id,)).fetchall()
    conn.close()
    return result


def update_season(season_id, season_number, title=""):
    conn = get_connection()
    season = conn.execute(
        "SELECT series_id FROM seasons WHERE id=?",
        (season_id,)
    ).fetchone()

    if not season:
        conn.close()
        return False

    try:
        conn.execute("""
            UPDATE seasons
            SET season_number=?, title=?
            WHERE id=?
        """, (season_number, title, season_id))
        conn.commit()
        sync_series_totals(season["series_id"], conn)
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def delete_season(season_id):
    conn = get_connection()
    season = conn.execute(
        "SELECT series_id FROM seasons WHERE id=?",
        (season_id,)
    ).fetchone()

    if season:
        series_id = season["series_id"]
        conn.execute("DELETE FROM seasons WHERE id=?", (season_id,))
        conn.commit()

        remaining = conn.execute(
            "SELECT COUNT(*) FROM seasons WHERE series_id=?",
            (series_id,)
        ).fetchone()[0]

        if remaining:
            sync_series_totals(series_id, conn)
        else:
            conn.execute("""
                UPDATE series
                SET total_seasons=0,
                    total_episodes=0,
                    watched_episodes=0
                WHERE id=?
            """, (series_id,))
            conn.commit()

    conn.close()


# =========================
# EPISODES
# =========================

def add_episode(season_id, episode_number, title="", synopsis=""):
    conn = get_connection()
    season = conn.execute(
        "SELECT series_id FROM seasons WHERE id=?",
        (season_id,)
    ).fetchone()

    if not season:
        conn.close()
        return False

    try:
        conn.execute("""
            INSERT INTO episodes
            (season_id, episode_number, title, synopsis)
            VALUES (?, ?, ?, ?)
        """, (season_id, episode_number, title, synopsis))
        conn.commit()
        sync_series_totals(season["series_id"], conn)
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_episodes(season_id):
    conn = get_connection()
    result = conn.execute("""
        SELECT * FROM episodes
        WHERE season_id=?
        ORDER BY episode_number
    """, (season_id,)).fetchall()
    conn.close()
    return result


def update_episode(episode_id, episode_number, title="", synopsis=""):
    conn = get_connection()
    episode = conn.execute("""
        SELECT s.series_id
        FROM episodes e
        JOIN seasons s ON s.id=e.season_id
        WHERE e.id=?
    """, (episode_id,)).fetchone()

    if not episode:
        conn.close()
        return False

    try:
        conn.execute("""
            UPDATE episodes
            SET episode_number=?, title=?, synopsis=?
            WHERE id=?
        """, (episode_number, title, synopsis, episode_id))
        conn.commit()
        sync_series_totals(episode["series_id"], conn)
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def set_episode_watched(episode_id, watched):
    conn = get_connection()
    episode = conn.execute("""
        SELECT s.series_id, e.watched
        FROM episodes e
        JOIN seasons s ON s.id=e.season_id
        WHERE e.id=?
    """, (episode_id,)).fetchone()

    if not episode:
        conn.close()
        return

    conn.execute("""
        UPDATE episodes
        SET watched=?,
            watched_at=CASE
                WHEN ?=1 THEN COALESCE(watched_at, CURRENT_TIMESTAMP)
                ELSE NULL
            END
        WHERE id=?
    """, (int(watched), int(watched), episode_id))

    conn.commit()

    if watched and not episode["watched"]:
        conn.execute("""
            INSERT INTO watch_events
            (media_type, media_id, event_type)
            VALUES ('Episode', ?, 'Episode Watched')
        """, (episode_id,))
        conn.commit()

    sync_series_totals(episode["series_id"], conn)
    conn.close()


def delete_episode(episode_id):
    conn = get_connection()
    episode = conn.execute("""
        SELECT s.series_id
        FROM episodes e
        JOIN seasons s ON s.id=e.season_id
        WHERE e.id=?
    """, (episode_id,)).fetchone()

    if episode:
        conn.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
        conn.commit()
        sync_series_totals(episode["series_id"], conn)

    conn.close()


def _get_series_episode_totals(conn, series_id):
    result = conn.execute("""
        SELECT
            COUNT(DISTINCT s.id) AS total_seasons,
            COUNT(e.id) AS total_episodes,
            COALESCE(SUM(e.watched), 0) AS watched_episodes
        FROM seasons s
        LEFT JOIN episodes e ON e.season_id=s.id
        WHERE s.series_id=?
    """, (series_id,)).fetchone()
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

        if completed:
            status_sql = "'Completed'"
        elif watched > 0:
            status_sql = "'Currently Watching'"
        else:
            status_sql = "status"

        conn.execute(f"""
            UPDATE series
            SET total_seasons=?,
                total_episodes=?,
                watched_episodes=?,
                status={status_sql},
                completed_at=CASE
                    WHEN ?=1
                    THEN COALESCE(completed_at, CURRENT_TIMESTAMP)
                    ELSE NULL
                END
            WHERE id=?
        """, (
            totals["total_seasons"],
            total,
            watched,
            int(completed),
            series_id
        ))

    conn.commit()

    if own:
        conn.close()


# =========================
# COLLECTIONS
# =========================

def add_collection(name, description=""):
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO collections (name, description)
            VALUES (?, ?)
        """, (name.strip(), description))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_collections():
    conn = get_connection()
    result = conn.execute("""
        SELECT c.*, COUNT(ci.id) AS total_items
        FROM collections c
        LEFT JOIN collection_items ci ON c.id=ci.collection_id
        GROUP BY c.id
        ORDER BY c.created_at DESC
    """).fetchall()
    conn.close()
    return result


def update_collection(collection_id, name, description):
    conn = get_connection()
    try:
        conn.execute("""
            UPDATE collections
            SET name=?, description=?
            WHERE id=?
        """, (name.strip(), description, collection_id))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def delete_collection(collection_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM collection_items WHERE collection_id=?",
        (collection_id,)
    )
    conn.execute(
        "DELETE FROM collections WHERE id=?",
        (collection_id,)
    )
    conn.commit()
    conn.close()


def add_collection_item(collection_id, media_type, media_id):
    if media_type not in ("Movie", "Series"):
        return False

    conn = get_connection()
    try:
        table = "movies" if media_type == "Movie" else "series"
        exists = conn.execute(
            f"SELECT id FROM {table} WHERE id=?",
            (media_id,)
        ).fetchone()

        if not exists:
            return False

        conn.execute("""
            INSERT INTO collection_items
            (collection_id, media_type, media_id)
            VALUES (?, ?, ?)
        """, (collection_id, media_type, media_id))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def remove_collection_item(collection_item_id):
    conn = get_connection()
    conn.execute(
        "DELETE FROM collection_items WHERE id=?",
        (collection_item_id,)
    )
    conn.commit()
    conn.close()


def get_collection_items(collection_id):
    conn = get_connection()
    result = conn.execute("""
        SELECT
            ci.id AS collection_item_id,
            ci.media_type,
            m.id, m.title, m.release_year, m.genre,
            m.country, m.poster, m.status, m.rating,
            m.runtime,
            NULL AS total_seasons,
            NULL AS total_episodes,
            NULL AS watched_episodes
        FROM collection_items ci
        JOIN movies m ON ci.media_id=m.id
        WHERE ci.collection_id=? AND ci.media_type='Movie'

        UNION ALL

        SELECT
            ci.id AS collection_item_id,
            ci.media_type,
            s.id, s.title, s.release_year, s.genre,
            s.country, s.poster, s.status, s.rating,
            NULL AS runtime,
            s.total_seasons,
            s.total_episodes,
            s.watched_episodes
        FROM collection_items ci
        JOIN series s ON ci.media_id=s.id
        WHERE ci.collection_id=? AND ci.media_type='Series'
        ORDER BY title COLLATE NOCASE
    """, (collection_id, collection_id)).fetchall()
    conn.close()
    return result


# =========================
# FAVORITES
# =========================

def set_favorite(media_type, media_id, favorite=True):
    if media_type not in ("Movie", "Series"):
        return False

    conn = get_connection()
    try:
        if favorite:
            if not media_exists(media_type, media_id, conn):
                return False

            conn.execute("""
                INSERT OR IGNORE INTO favorites (media_type, media_id)
                VALUES (?, ?)
            """, (media_type, media_id))
        else:
            conn.execute("""
                DELETE FROM favorites
                WHERE media_type=? AND media_id=?
            """, (media_type, media_id))

        conn.commit()
        return True
    finally:
        conn.close()


def is_favorite(media_type, media_id):
    conn = get_connection()
    result = conn.execute("""
        SELECT id FROM favorites
        WHERE media_type=? AND media_id=?
    """, (media_type, media_id)).fetchone()
    conn.close()
    return result is not None


def get_favorites():
    conn = get_connection()
    result = conn.execute("""
        SELECT
            'Movie' AS media_type,
            m.id, m.title, m.release_year, m.genre,
            m.country, m.poster, m.status, m.rating,
            m.runtime, NULL AS total_seasons,
            NULL AS total_episodes, NULL AS watched_episodes,
            f.created_at AS favorited_at
        FROM favorites f
        JOIN movies m ON m.id=f.media_id
        WHERE f.media_type='Movie'

        UNION ALL

        SELECT
            'Series' AS media_type,
            s.id, s.title, s.release_year, s.genre,
            s.country, s.poster, s.status, s.rating,
            NULL AS runtime, s.total_seasons,
            s.total_episodes, s.watched_episodes,
            f.created_at AS favorited_at
        FROM favorites f
        JOIN series s ON s.id=f.media_id
        WHERE f.media_type='Series'

        ORDER BY favorited_at DESC
    """).fetchall()
    conn.close()
    return result


# =========================
# REVIEWS & NOTES v1.7
# =========================

def save_review(media_type, media_id, review_title,
                review_text, rating, watched_on=None):
    if not media_exists(media_type, media_id):
        return False

    conn = get_connection()
    conn.execute("""
        INSERT INTO reviews
        (media_type, media_id, review_title, review_text,
         rating, watched_on, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(media_type, media_id)
        DO UPDATE SET
            review_title=excluded.review_title,
            review_text=excluded.review_text,
            rating=excluded.rating,
            watched_on=excluded.watched_on,
            updated_at=CURRENT_TIMESTAMP
    """, (
        media_type, media_id, review_title,
        review_text, rating, watched_on
    ))
    conn.commit()
    conn.close()
    return True


def get_review(media_type, media_id):
    conn = get_connection()
    result = conn.execute("""
        SELECT * FROM reviews
        WHERE media_type=? AND media_id=?
    """, (media_type, media_id)).fetchone()
    conn.close()
    return result


def get_reviews():
    conn = get_connection()
    result = conn.execute("""
        SELECT
            r.*,
            CASE
                WHEN r.media_type='Movie' THEN m.title
                ELSE s.title
            END AS media_title,
            CASE
                WHEN r.media_type='Movie' THEN m.poster
                ELSE s.poster
            END AS poster
        FROM reviews r
        LEFT JOIN movies m
            ON r.media_type='Movie' AND r.media_id=m.id
        LEFT JOIN series s
            ON r.media_type='Series' AND r.media_id=s.id
        ORDER BY r.updated_at DESC
    """).fetchall()
    conn.close()
    return result


def delete_review(review_id):
    conn = get_connection()
    conn.execute("DELETE FROM reviews WHERE id=?", (review_id,))
    conn.commit()
    conn.close()


# =========================
# SMART WATCHLIST v1.7
# =========================

def save_watchlist_detail(media_type, media_id,
                          priority="Normal", target_date=None, note=""):
    if not media_exists(media_type, media_id):
        return False

    conn = get_connection()
    conn.execute("""
        INSERT INTO watchlist_details
        (media_type, media_id, priority, target_date, note)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(media_type, media_id)
        DO UPDATE SET
            priority=excluded.priority,
            target_date=excluded.target_date,
            note=excluded.note
    """, (media_type, media_id, priority, target_date, note))
    conn.commit()
    conn.close()
    return True


def get_watchlist_detail(media_type, media_id):
    conn = get_connection()
    result = conn.execute("""
        SELECT * FROM watchlist_details
        WHERE media_type=? AND media_id=?
    """, (media_type, media_id)).fetchone()
    conn.close()
    return result


def get_watchlist_details():
    conn = get_connection()

    result = conn.execute("""
        SELECT *
        FROM (
            SELECT
                'Movie' AS media_type,
                m.id,
                m.title,
                m.release_year,
                m.genre,
                m.poster,
                m.status,
                m.rating,
                COALESCE(d.priority, 'Normal') AS priority,
                d.target_date AS target_date,
                d.note AS note
            FROM movies m
            LEFT JOIN watchlist_details d
                ON d.media_type = 'Movie'
                AND d.media_id = m.id
            WHERE m.status = 'Plan to Watch'

            UNION ALL

            SELECT
                'Series' AS media_type,
                s.id,
                s.title,
                s.release_year,
                s.genre,
                s.poster,
                s.status,
                s.rating,
                COALESCE(d.priority, 'Normal') AS priority,
                d.target_date AS target_date,
                d.note AS note
            FROM series s
            LEFT JOIN watchlist_details d
                ON d.media_type = 'Series'
                AND d.media_id = s.id
            WHERE s.status = 'Plan to Watch'
        ) AS watchlist
        ORDER BY
            CASE priority
                WHEN 'High' THEN 1
                WHEN 'Normal' THEN 2
                WHEN 'Low' THEN 3
                ELSE 2
            END ASC,
            CASE
                WHEN target_date IS NULL THEN 1
                ELSE 0
            END ASC,
            target_date ASC,
            title COLLATE NOCASE ASC
    """).fetchall()

    conn.close()
    return result


# =========================
# MOOD MATCHMAKER SESSIONS
# =========================

def log_watch_session(media_type, media_id, mood, available_minutes=120,
                      audience="Solo", match_score=0):
    if not media_exists(media_type, media_id):
        return False
    conn = get_connection()
    conn.execute("""
        INSERT INTO watch_sessions
            (media_type, media_id, mood, available_minutes, audience, match_score)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        media_type, media_id, mood,
        max(15, int(available_minutes or 120)),
        audience, int(match_score or 0)
    ))
    conn.commit()
    conn.close()
    return True


def get_watch_sessions(limit=30):
    conn = get_connection()
    rows = conn.execute("""
        SELECT
            ws.*,
            CASE WHEN ws.media_type='Movie' THEN m.title ELSE s.title END AS title,
            CASE WHEN ws.media_type='Movie' THEN m.poster ELSE s.poster END AS poster
        FROM watch_sessions ws
        LEFT JOIN movies m ON ws.media_type='Movie' AND ws.media_id=m.id
        LEFT JOIN series s ON ws.media_type='Series' AND ws.media_id=s.id
        ORDER BY ws.created_at DESC, ws.id DESC
        LIMIT ?
    """, (int(limit),)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_watch_session_feedback(session_id, feedback):
    if feedback not in ("Pending", "Hit", "Miss"):
        return False
    conn = get_connection()
    conn.execute(
        "UPDATE watch_sessions SET feedback=? WHERE id=?",
        (feedback, int(session_id))
    )
    conn.commit()
    conn.close()
    return True


# =========================
# COMMUNITY API
# =========================

def social_password_hash(password, salt=None):
    import hashlib, secrets
    salt = salt or secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 240000).hex()
    return value, salt


def social_register(username, display_name, password):
    username = (username or "").strip().lower()
    display_name = (display_name or "").strip()
    if not re.fullmatch(r"[a-z0-9_]{3,24}", username):
        return False, "Username 3–24 karakter, hanya huruf kecil, angka, dan underscore."
    if not 2 <= len(display_name) <= 40:
        return False, "Nama tampilan harus 2–40 karakter."
    if len(password or "") < 8:
        return False, "Password minimal 8 karakter."
    hashed, salt = social_password_hash(password)
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO social_users(username,display_name,password_hash,password_salt) VALUES(?,?,?,?)",
            (username, display_name, hashed, salt)
        )
        conn.commit()
        row = conn.execute(
            "SELECT id,username,display_name,bio,is_private FROM social_users WHERE username=?",
            (username,)
        ).fetchone()
        return True, dict(row)
    except sqlite3.IntegrityError:
        return False, "Username sudah digunakan."
    finally:
        conn.close()


def social_login(username, password):
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM social_users WHERE username=? COLLATE NOCASE",
        ((username or "").strip(),)
    ).fetchone()
    conn.close()
    if not row:
        return None
    import hmac
    hashed, _ = social_password_hash(password or "", row["password_salt"])
    if not hmac.compare_digest(hashed, row["password_hash"]):
        return None
    return {
        "id": row["id"], "username": row["username"], "display_name": row["display_name"],
        "bio": row["bio"], "is_private": bool(row["is_private"])
    }


def social_get_user(uid):
    c = get_connection()
    r = c.execute("""
        SELECT u.id,u.username,u.display_name,u.bio,u.is_private,
          (SELECT COUNT(*) FROM social_follows WHERE following_id=u.id AND status='accepted') followers,
          (SELECT COUNT(*) FROM social_follows WHERE follower_id=u.id AND status='accepted') following
        FROM social_users u WHERE u.id=?
    """, (uid,)).fetchone()
    c.close()
    return dict(r) if r else None


def social_search_users(query, uid):
    c = get_connection()
    rows = c.execute("""
        SELECT u.id,u.username,u.display_name,u.bio,u.is_private,
          (SELECT COUNT(*) FROM social_follows WHERE following_id=u.id AND status='accepted') followers,
          (SELECT status FROM social_follows WHERE follower_id=? AND following_id=u.id) follow_status
        FROM social_users u
        WHERE u.id<>? AND (u.username LIKE ? OR u.display_name LIKE ?)
          AND NOT EXISTS(
              SELECT 1 FROM social_blocks b
              WHERE (b.blocker_id=? AND b.blocked_id=u.id) OR (b.blocker_id=u.id AND b.blocked_id=?)
          )
        ORDER BY followers DESC LIMIT 50
    """, (uid, uid, f"%{query}%", f"%{query}%", uid, uid)).fetchall()
    c.close()
    return [dict(x) for x in rows]


def social_follow(uid, target):
    if uid == target:
        return False
    c = get_connection()
    row = c.execute("SELECT is_private FROM social_users WHERE id=?", (target,)).fetchone()
    blocked = c.execute("""
        SELECT 1 FROM social_blocks
        WHERE (blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?)
    """, (uid, target, target, uid)).fetchone()
    if not row or blocked:
        c.close()
        return False
    c.execute(
        "INSERT OR IGNORE INTO social_follows(follower_id,following_id,status) VALUES(?,?,?)",
        (uid, target, "pending" if row["is_private"] else "accepted")
    )
    c.commit()
    c.close()
    return True


def social_unfollow(uid, target):
    c = get_connection()
    c.execute("DELETE FROM social_follows WHERE follower_id=? AND following_id=?", (uid, target))
    c.commit()
    c.close()


def social_requests(uid):
    c = get_connection()
    rows = c.execute("""
        SELECT f.follower_id,u.username,u.display_name
        FROM social_follows f
        JOIN social_users u ON u.id=f.follower_id
        WHERE f.following_id=? AND f.status='pending'
    """, (uid,)).fetchall()
    c.close()
    return [dict(x) for x in rows]


def social_respond_follow(owner, follower, accept):
    c = get_connection()
    c.execute(
        "UPDATE social_follows SET status=? WHERE following_id=? AND follower_id=? AND status='pending'",
        ("accepted" if accept else "rejected", owner, follower)
    )
    c.commit()
    c.close()


def social_update_profile(uid, name, bio, private):
    c = get_connection()
    c.execute(
        "UPDATE social_users SET display_name=?,bio=?,is_private=? WHERE id=?",
        ((name or "").strip()[:40], (bio or "").strip()[:240], int(private), uid)
    )
    c.commit()
    c.close()


def social_create_post(uid, title, kind, review, rating, spoiler, visibility):
    title = (title or "").strip()
    if not title or len(title) > 120 or kind not in ("Movie", "Series") or visibility not in ("public", "followers"):
        return False
    c = get_connection()
    c.execute("""
        INSERT INTO social_posts(user_id,title,media_type,review_text,rating,spoiler,visibility)
        VALUES(?,?,?,?,?,?,?)
    """, (uid, title, kind, (review or "")[:1500], float(rating), int(spoiler), visibility))
    c.commit()
    c.close()
    return True


def social_feed(uid):
    c = get_connection()
    rows = c.execute("""
        SELECT p.*,u.username,u.display_name,
          (SELECT COUNT(*) FROM social_likes WHERE post_id=p.id) likes,
          (SELECT COUNT(*) FROM social_comments WHERE post_id=p.id) comments,
          EXISTS(SELECT 1 FROM social_likes WHERE post_id=p.id AND user_id=?) liked
        FROM social_posts p
        JOIN social_users u ON u.id=p.user_id
        WHERE (p.user_id=? OR p.visibility='public' OR
           (p.visibility='followers' AND EXISTS(
               SELECT 1 FROM social_follows f
               WHERE f.follower_id=? AND f.following_id=p.user_id AND f.status='accepted'
           )))
          AND (u.is_private=0 OR p.user_id=? OR EXISTS(
              SELECT 1 FROM social_follows pf
              WHERE pf.follower_id=? AND pf.following_id=p.user_id AND pf.status='accepted'
          ))
          AND NOT EXISTS(
              SELECT 1 FROM social_blocks b
              WHERE (b.blocker_id=? AND b.blocked_id=p.user_id) OR (b.blocker_id=p.user_id AND b.blocked_id=?)
          )
        ORDER BY p.created_at DESC LIMIT 100
    """, (uid, uid, uid, uid, uid, uid, uid)).fetchall()
    c.close()
    return [dict(x) for x in rows]


def social_delete_post(pid, uid):
    c = get_connection()
    c.execute("DELETE FROM social_posts WHERE id=? AND user_id=?", (pid, uid))
    c.commit()
    c.close()


def social_like(pid, uid):
    c = get_connection()
    exists = c.execute("SELECT 1 FROM social_likes WHERE post_id=? AND user_id=?", (pid, uid)).fetchone()
    if exists:
        c.execute("DELETE FROM social_likes WHERE post_id=? AND user_id=?", (pid, uid))
    else:
        c.execute("INSERT OR IGNORE INTO social_likes(post_id,user_id) VALUES(?,?)", (pid, uid))
    c.commit()
    c.close()


def social_comments(pid):
    c = get_connection()
    rows = c.execute(
        "SELECT c.*,u.username FROM social_comments c JOIN social_users u ON u.id=c.user_id WHERE c.post_id=? ORDER BY c.created_at",
        (pid,)
    ).fetchall()
    c.close()
    return [dict(x) for x in rows]


def social_comment(pid, uid, body):
    body = (body or "").strip()
    if not body or len(body) > 500:
        return False
    c = get_connection()
    c.execute("""
        INSERT INTO social_comments(post_id,user_id,comment_text)
        SELECT ?,?,? WHERE EXISTS(
            SELECT 1 FROM social_posts p
            JOIN social_users u ON u.id=p.user_id
            WHERE p.id=? AND (
                p.user_id=?
                OR (u.is_private=0 AND p.visibility='public')
                OR (p.visibility='followers' AND EXISTS(
                    SELECT 1 FROM social_follows
                    WHERE follower_id=? AND following_id=p.user_id AND status='accepted'
                ))
            )
        )
    """, (pid, uid, body, pid, uid, uid))
    ok = c.execute("SELECT changes()").fetchone()[0] > 0
    c.commit()
    c.close()
    return ok


def social_block(uid, target):
    c = get_connection()
    c.execute("INSERT OR IGNORE INTO social_blocks(blocker_id,blocked_id) VALUES(?,?)", (uid, target))
    c.execute(
        "DELETE FROM social_follows WHERE (follower_id=? AND following_id=?) OR (follower_id=? AND following_id=?)",
        (uid, target, target, uid)
    )
    c.commit()
    c.close()


def social_report(uid, pid, reason, details):
    c = get_connection()
    c.execute(
        "INSERT INTO social_reports(reporter_id,post_id,reason,details) VALUES(?,?,?,?)",
        (uid, pid, reason, (details or "")[:500])
    )
    c.commit()
    c.close()


def social_create_list(uid, name, description, visibility):
    name = (name or "").strip()
    if not name or len(name) > 80 or visibility not in ("public", "followers"):
        return False
    c = get_connection()
    c.execute(
        "INSERT INTO social_watchlists(user_id,name,description,visibility) VALUES(?,?,?,?)",
        (uid, name, (description or "")[:300], visibility)
    )
    c.commit()
    c.close()
    return True


def social_lists(uid):
    c = get_connection()
    rows = c.execute("""
        SELECT w.*,u.username,COUNT(i.id) item_count
        FROM social_watchlists w
        JOIN social_users u ON u.id=w.user_id
        LEFT JOIN social_watchlist_items i ON i.watchlist_id=w.id
        WHERE w.user_id=?
           OR (u.is_private=0 AND w.visibility='public')
           OR (w.visibility='followers' AND EXISTS(
               SELECT 1 FROM social_follows f
               WHERE f.follower_id=? AND f.following_id=w.user_id AND f.status='accepted'
           ))
        GROUP BY w.id ORDER BY w.created_at DESC LIMIT 100
    """, (uid, uid)).fetchall()
    c.close()
    return [dict(x) for x in rows]


def social_list_items(lid):
    c = get_connection()
    rows = c.execute("SELECT * FROM social_watchlist_items WHERE watchlist_id=? ORDER BY id DESC", (lid,)).fetchall()
    c.close()
    return [dict(x) for x in rows]


def social_add_list_item(lid, uid, title, kind, year, note):
    title = (title or "").strip()
    if not title or kind not in ("Movie", "Series"):
        return False
    c = get_connection()
    owner = c.execute("SELECT user_id FROM social_watchlists WHERE id=?", (lid,)).fetchone()
    if not owner or owner["user_id"] != uid:
        c.close()
        return False
    c.execute(
        "INSERT INTO social_watchlist_items(watchlist_id,title,media_type,release_year,note) VALUES(?,?,?,?,?)",
        (lid, title, kind, year, (note or "")[:240])
    )
    c.commit()
    c.close()
    return True
