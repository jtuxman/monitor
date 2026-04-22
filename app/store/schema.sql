-- SQLite schema para monitor-snmp-web
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS devices (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    name                  TEXT NOT NULL UNIQUE,
    ip                    TEXT NOT NULL,
    mac                   TEXT,
    site                  TEXT,
    config_path           TEXT,
    config_file_order     INTEGER DEFAULT 0,
    config_index_in_file  INTEGER DEFAULT 0,
    group_name            TEXT,
    last_seen             TEXT,
    status                TEXT DEFAULT 'UNKNOWN'
);

CREATE INDEX IF NOT EXISTS idx_devices_ip ON devices(ip);

CREATE TABLE IF NOT EXISTS metrics (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  INTEGER NOT NULL,
    key        TEXT NOT NULL,
    value      REAL,
    value_text TEXT,
    ts         TEXT NOT NULL,
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_metrics_dev_key_ts ON metrics(device_id, key, ts);

CREATE TABLE IF NOT EXISTS checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   INTEGER NOT NULL,
    type        TEXT NOT NULL,       -- ping|http|ssh|snmp
    ok          INTEGER NOT NULL,    -- 0/1
    latency_ms  REAL,
    detail      TEXT,
    ts          TEXT NOT NULL,
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_checks_dev_type_ts ON checks(device_id, type, ts);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  INTEGER,
    type       TEXT NOT NULL,        -- STATE_CHANGE, MAC_FLAP, LINK_DOWN, TRAP, ...
    level      TEXT NOT NULL,        -- info|warn|critical
    message    TEXT NOT NULL,
    data_json  TEXT,
    ts         TEXT NOT NULL,
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_events_dev_ts ON events(device_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events(type, ts);

CREATE TABLE IF NOT EXISTS syslog (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  INTEGER,
    facility   INTEGER,
    severity   INTEGER,
    message    TEXT NOT NULL,
    raw        TEXT,
    ts         TEXT NOT NULL,
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_syslog_dev_ts ON syslog(device_id, ts);

CREATE TABLE IF NOT EXISTS macflaps (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  INTEGER,
    mac        TEXT NOT NULL,
    vlan       INTEGER,
    port_a     TEXT,
    port_b     TEXT,
    ts         TEXT NOT NULL,
    FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_macflaps_dev_ts ON macflaps(device_id, ts);
CREATE INDEX IF NOT EXISTS idx_macflaps_mac ON macflaps(mac);

CREATE TABLE IF NOT EXISTS alerts_sent (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    subject         TEXT NOT NULL,
    recipients      TEXT NOT NULL,    -- CSV
    event_ids_json  TEXT,
    status          TEXT NOT NULL,    -- ok|error
    error           TEXT
);
