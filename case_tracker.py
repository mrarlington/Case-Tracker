"""
Daily Case Tracker
------------------
A small Tkinter app to log the cases you work on each day.

- Enter cases with a case number, status and a summary/notes
- See today's count, the selected day's count and the overall total
- Keep a daily note (end-of-day summary) for each date
- Browse a day-by-day history, export everything to CSV

Data is stored in 'cases.db' (SQLite) next to this script.
Run with:  python case_tracker.py
"""

import csv
import math
import sqlite3
import subprocess
import sys
import threading
import tkinter as tk
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

DB_PATH = Path(__file__).with_name("cases.db")
DATE_FMT = "%Y-%m-%d"
STATUSES = ["Open", "In Progress", "Pending", "Escalated", "Resolved", "Closed",
            "Transferred"]
HANDOFF_ROLES = ["TAM", "Engineer", "Other"]
REMINDER_KINDS = ["Meeting", "Case reminder", "Other"]
REPEATS = ["Once", "Daily", "Weekdays (Mon-Fri)", "Weekly"]
STAMP_FMT = "%Y-%m-%d %H:%M:%S"
DEFAULT_DAILY_TARGET = 7          # minimum cases assigned (logged) per working day
DEFAULT_CLOSED_PER_DAY = 2.8      # closed cases expected per working day, per month
CANCEL_REASONS = ["Meeting cancelled", "Customer resolved the issue", "Case closed",
                  "Handled by someone else", "No longer needed", "Rescheduled",
                  "Other"]


def parse_time(text):
    """Accept HH:MM or HH:MM:SS (24-hour). Returns the normalised text or None."""
    text = (text or "").strip()
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).strftime(fmt)
        except ValueError:
            continue
    return None


def next_occurrence(due, rule, now):
    """Next time after `now` for a repeating reminder that was due at `due`."""
    nxt = due
    if rule.startswith("Weekdays"):
        while nxt <= now or nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        return nxt
    step = timedelta(days=7 if rule == "Weekly" else 1)
    while nxt <= now:
        nxt += step
    return nxt


def handed_text(row):
    """'TAM: Name' for cases handed off to someone else, otherwise ''."""
    if row["status"] != "Transferred":
        return ""
    bits = [row["handed_role"] or "", row["handed_to"] or ""]
    return ": ".join(b for b in bits if b)


def feedback_text(row):
    pos, neg = row["positive"], row["negative"]
    if pos and neg:
        return "Positive + Negative"
    if pos:
        return "Positive"
    if neg:
        return "Negative"
    return ""


# ---------------------------------------------------------------- database
class Database:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_date TEXT NOT NULL,
                case_no TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_notes (
                case_date TEXT PRIMARY KEY,
                note TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS holidays (
                hol_date TEXT PRIMARY KEY,
                name TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS closed_extra (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_no TEXT NOT NULL,
                closed_date TEXT NOT NULL,
                notes TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                case_no TEXT DEFAULT '',
                next_due TEXT NOT NULL,
                repeat_rule TEXT DEFAULT 'Once',
                notes TEXT DEFAULT '',
                active INTEGER DEFAULT 1,
                snooze_until TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            CREATE TABLE IF NOT EXISTS reminder_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reminder_id INTEGER,
                title TEXT,
                case_no TEXT DEFAULT '',
                action TEXT,
                reason TEXT,
                due TEXT,
                logged_at TEXT
            );
            """
        )
        self.conn.commit()
        self._migrate()

    def _migrate(self):
        """Add new columns to databases created by earlier versions."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(cases)")}
        if "case_time" not in cols:
            self.conn.execute("ALTER TABLE cases ADD COLUMN case_time TEXT DEFAULT ''")
        if "positive" not in cols:
            self.conn.execute("ALTER TABLE cases ADD COLUMN positive INTEGER DEFAULT 0")
        if "negative" not in cols:
            self.conn.execute("ALTER TABLE cases ADD COLUMN negative INTEGER DEFAULT 0")
        if "poc" not in cols:
            self.conn.execute("ALTER TABLE cases ADD COLUMN poc INTEGER DEFAULT 0")
        if "closed_at" not in cols:
            self.conn.execute("ALTER TABLE cases ADD COLUMN closed_at TEXT DEFAULT ''")
        for col in ("handed_role", "handed_to", "handed_at", "handed_note"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE cases ADD COLUMN {col} TEXT DEFAULT ''")
        rcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(reminders)")}
        for col in ("cancel_reason", "cancelled_at"):
            if col not in rcols:
                self.conn.execute(f"ALTER TABLE reminders ADD COLUMN {col} TEXT DEFAULT ''")
        # Old entries: use the time they were originally logged
        self.conn.execute(
            "UPDATE cases SET case_time = substr(created_at, 12, 5) "
            "WHERE case_time IS NULL OR case_time = ''"
        )
        # Cases already marked Closed: use their logged date/time as the closed time
        self.conn.execute(
            "UPDATE cases SET closed_at = case_date || ' ' || case_time "
            "WHERE status = 'Closed' AND (closed_at IS NULL OR closed_at = '')"
        )
        self.conn.commit()

    def add_case(self, d, t, no, status, summary, pos, neg, poc=False):
        closed = datetime.now().strftime("%Y-%m-%d %H:%M") if status == "Closed" else ""
        self.conn.execute(
            "INSERT INTO cases (case_date, case_time, case_no, status, summary, "
            "positive, negative, poc, closed_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (d, t, no, status, summary, int(pos), int(neg), int(poc), closed,
             datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.commit()

    def update_case(self, cid, d, t, no, status, summary, pos, neg, poc=False):
        row = self.conn.execute(
            "SELECT closed_at FROM cases WHERE id=?", (cid,)).fetchone()
        prev = (row["closed_at"] if row else "") or ""
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        # Keep the original closed time if it was already closed; clear it if reopened
        closed = (prev or now) if status == "Closed" else ""
        self.conn.execute(
            "UPDATE cases SET case_date=?, case_time=?, case_no=?, status=?, "
            "summary=?, positive=?, negative=?, poc=?, closed_at=? WHERE id=?",
            (d, t, no, status, summary, int(pos), int(neg), int(poc), closed, cid),
        )
        if status != "Transferred":   # taken back / reopened: forget the hand-off details
            self.conn.execute(
                "UPDATE cases SET handed_role='', handed_to='', handed_at='', "
                "handed_note='' WHERE id=?", (cid,))
        self.conn.commit()

    # --- hand-offs to a TAM / another engineer ---
    def set_handoff(self, cid, role, name, at, note):
        self.conn.execute(
            "UPDATE cases SET status='Transferred', handed_role=?, handed_to=?, "
            "handed_at=?, handed_note=? WHERE id=?", (role, name, at, note, cid))
        self.conn.commit()

    def take_back(self, cid):
        self.conn.execute(
            "UPDATE cases SET status='In Progress', handed_role='', handed_to='', "
            "handed_at='', handed_note='' WHERE id=?", (cid,))
        self.conn.commit()

    def handed_cases(self):
        return self.conn.execute(
            "SELECT * FROM cases WHERE status='Transferred' "
            "ORDER BY handed_at DESC, id DESC").fetchall()

    def count_queue(self):
        """Cases still with me: not closed and not handed off."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM cases WHERE status NOT IN ('Closed','Transferred')"
        ).fetchone()[0]

    # --- reminders (case follow-ups and meetings) ---
    _EFF = "COALESCE(NULLIF(snooze_until,''), next_due)"

    def add_reminder(self, kind, title, case_no, due, rule, notes):
        self.conn.execute(
            "INSERT INTO reminders (kind, title, case_no, next_due, repeat_rule, notes) "
            "VALUES (?,?,?,?,?,?)", (kind, title, case_no, due, rule, notes))
        self.conn.commit()

    def update_reminder(self, rid, kind, title, case_no, due, rule, notes):
        self.conn.execute(
            "UPDATE reminders SET kind=?, title=?, case_no=?, next_due=?, repeat_rule=?, "
            "notes=?, active=1, snooze_until='' WHERE id=?",
            (kind, title, case_no, due, rule, notes, rid))
        self.conn.commit()

    def delete_reminder(self, rid):
        self.conn.execute("DELETE FROM reminders WHERE id=?", (rid,))
        self.conn.commit()

    def reminders(self, show_done=False):
        return self.conn.execute(
            f"SELECT *, {self._EFF} AS eff FROM reminders "
            "WHERE active=1 OR ? ORDER BY active DESC, eff ASC", (int(show_done),)
        ).fetchall()

    def due_reminders(self, now_stamp):
        return self.conn.execute(
            f"SELECT *, {self._EFF} AS eff FROM reminders "
            f"WHERE active=1 AND {self._EFF} <= ? ORDER BY eff", (now_stamp,)
        ).fetchall()

    def next_reminder(self):
        return self.conn.execute(
            f"SELECT *, {self._EFF} AS eff FROM reminders WHERE active=1 "
            "ORDER BY eff ASC LIMIT 1").fetchone()

    def snooze(self, rid, until_stamp):
        self.conn.execute(
            "UPDATE reminders SET snooze_until=? WHERE id=?", (until_stamp, rid))
        self.conn.commit()

    def cancel_reminder(self, rid, reason, scope="series"):
        """Cancel a reminder with a reason. scope 'once' skips just this time of a
        repeating reminder; otherwise the whole reminder is cancelled."""
        row = self.conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
        if not row:
            return
        now = datetime.now()
        if scope == "once" and row["repeat_rule"] != "Once":
            action = "Skipped"
            due = datetime.strptime(row["next_due"], STAMP_FMT)
            nxt = next_occurrence(due, row["repeat_rule"], max(now, due))
            self.conn.execute(
                "UPDATE reminders SET next_due=?, snooze_until='' WHERE id=?",
                (nxt.strftime(STAMP_FMT), rid))
        else:
            action = "Cancelled"
            self.conn.execute(
                "UPDATE reminders SET active=0, snooze_until='', cancel_reason=?, "
                "cancelled_at=? WHERE id=?", (reason, now.strftime(STAMP_FMT), rid))
        self.conn.execute(
            "INSERT INTO reminder_log (reminder_id, title, case_no, action, reason, due, "
            "logged_at) VALUES (?,?,?,?,?,?,?)",
            (rid, row["title"], row["case_no"], action, reason, row["next_due"],
             now.strftime(STAMP_FMT)))
        self.conn.commit()

    def reminder_log_rows(self):
        return self.conn.execute("SELECT * FROM reminder_log ORDER BY id DESC").fetchall()

    # --- settings and KPI data ---
    def get_setting(self, key, default):
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key, value):
        self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
        self.conn.commit()

    def kpi_month(self, m):
        """({date: cases assigned}, {date: cases closed}) for month m ('YYYY-MM')."""
        assigned = {r["case_date"]: r["n"] for r in self.conn.execute(
            "SELECT case_date, COUNT(*) AS n FROM cases "
            "WHERE substr(case_date,1,7)=? GROUP BY case_date", (m,))}
        closed = {r["d"]: r["n"] for r in self.conn.execute(
            "SELECT substr(closed_at,1,10) AS d, COUNT(*) AS n FROM cases "
            "WHERE status='Closed' AND substr(closed_at,1,7)=? GROUP BY d", (m,))}
        for r in self.closed_extras():          # earlier (pre-app) closed cases count too
            if r["closed_date"][:7] == m:
                closed[r["closed_date"]] = closed.get(r["closed_date"], 0) + 1
        return assigned, closed

    def complete(self, rid, now=None):
        """Dismiss: one-off reminders become Done, repeating ones move to the next time."""
        now = now or datetime.now()
        row = self.conn.execute("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
        if not row:
            return
        if row["repeat_rule"] == "Once":
            self.conn.execute(
                "UPDATE reminders SET active=0, snooze_until='' WHERE id=?", (rid,))
        else:
            due = datetime.strptime(row["next_due"], STAMP_FMT)
            nxt = next_occurrence(due, row["repeat_rule"], max(now, due))
            self.conn.execute(
                "UPDATE reminders SET next_due=?, snooze_until='' WHERE id=?",
                (nxt.strftime(STAMP_FMT), rid))
        self.conn.commit()

    def closed_cases(self):
        return self.conn.execute(
            "SELECT * FROM cases WHERE status='Closed' "
            "ORDER BY closed_at DESC, id DESC"
        ).fetchall()

    def count_closed(self):
        n = self.conn.execute(
            "SELECT COUNT(*) FROM cases WHERE status='Closed'").fetchone()[0]
        return n + len(self.closed_extras())

    # --- closed cases entered by number ---
    def find_cases(self, no):
        return self.conn.execute(
            "SELECT id, status FROM cases WHERE LOWER(case_no)=LOWER(?)", (no,)).fetchall()

    def close_cases(self, ids, closed_at):
        for cid in ids:
            self.conn.execute(
                "UPDATE cases SET status='Closed', closed_at=? WHERE id=?", (closed_at, cid))
        self.conn.commit()

    def extra_exists(self, no):
        return self.conn.execute(
            "SELECT 1 FROM closed_extra WHERE LOWER(case_no)=LOWER(?)", (no,)
        ).fetchone() is not None

    def add_closed_extra(self, no, d, notes):
        self.conn.execute(
            "INSERT INTO closed_extra (case_no, closed_date, notes) VALUES (?,?,?)",
            (no, d, notes))
        self.conn.commit()

    def delete_closed_extra(self, xid):
        self.conn.execute("DELETE FROM closed_extra WHERE id=?", (xid,))
        self.conn.commit()

    def closed_extras(self):
        """Earlier closed cases, skipping any that are now closed in the Cases list."""
        rows = self.conn.execute(
            "SELECT * FROM closed_extra ORDER BY closed_date DESC, id DESC").fetchall()
        closed_nos = {r["case_no"].lower() for r in self.conn.execute(
            "SELECT case_no FROM cases WHERE status='Closed'")}
        return [r for r in rows if r["case_no"].lower() not in closed_nos]

    # --- public holidays (not counted as working days) ---
    def holidays(self):
        return self.conn.execute(
            "SELECT * FROM holidays ORDER BY hol_date DESC").fetchall()

    def holiday_map(self):
        return {r["hol_date"]: r["name"] for r in self.holidays()}

    def add_holiday(self, d, name):
        self.conn.execute(
            "INSERT INTO holidays (hol_date, name) VALUES (?,?) "
            "ON CONFLICT(hol_date) DO UPDATE SET name=excluded.name", (d, name))
        self.conn.commit()

    def delete_holiday(self, d):
        self.conn.execute("DELETE FROM holidays WHERE hol_date=?", (d,))
        self.conn.commit()

    def delete_case(self, cid):
        self.conn.execute("DELETE FROM cases WHERE id=?", (cid,))
        self.conn.commit()

    def cases_for(self, d=None):
        if d:
            q = "SELECT * FROM cases WHERE case_date=? ORDER BY case_time DESC, id DESC"
            return self.conn.execute(q, (d,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM cases ORDER BY case_date DESC, case_time DESC, id DESC"
        ).fetchall()

    def exists(self, d, no, exclude_id=None):
        row = self.conn.execute(
            "SELECT id FROM cases WHERE case_date=? AND LOWER(case_no)=LOWER(?) AND id IS NOT ?",
            (d, no, exclude_id),
        ).fetchone()
        return row is not None

    def count(self, d=None):
        if d:
            q, a = "SELECT COUNT(*) FROM cases WHERE case_date=?", (d,)
        else:
            q, a = "SELECT COUNT(*) FROM cases", ()
        return self.conn.execute(q, a).fetchone()[0]

    def history(self):
        return self.conn.execute(
            "SELECT case_date, COUNT(*) AS n FROM cases "
            "GROUP BY case_date ORDER BY case_date DESC"
        ).fetchall()

    def monthly(self):
        return self.conn.execute(
            "SELECT substr(case_date,1,7) AS m, COUNT(*) AS n, "
            "COUNT(DISTINCT CASE WHEN case_date NOT IN (SELECT hol_date FROM holidays) "
            "THEN case_date END) AS days, "
            "COALESCE(SUM(CASE WHEN case_date NOT IN (SELECT hol_date FROM holidays) "
            "THEN 1 ELSE 0 END),0) AS work_n, "
            "COALESCE(SUM(positive),0) AS pos, COALESCE(SUM(negative),0) AS neg, "
            "COALESCE(SUM(poc),0) AS poc, "
            "COALESCE(SUM(status='Closed'),0) AS closed, "
            "COALESCE(SUM(status='Transferred'),0) AS handed "
            "FROM cases "
            "GROUP BY m ORDER BY m DESC"
        ).fetchall()

    def month_days(self, m):
        return self.conn.execute(
            "SELECT case_date, COUNT(*) AS n FROM cases "
            "WHERE substr(case_date,1,7)=? GROUP BY case_date ORDER BY case_date",
            (m,),
        ).fetchall()

    def month_status(self, m):
        return self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM cases "
            "WHERE substr(case_date,1,7)=? GROUP BY status ORDER BY n DESC",
            (m,),
        ).fetchall()

    def month_cases(self, m):
        return self.conn.execute(
            "SELECT * FROM cases WHERE substr(case_date,1,7)=? ORDER BY case_date, case_time, id",
            (m,),
        ).fetchall()

    def get_note(self, d):
        row = self.conn.execute(
            "SELECT note FROM daily_notes WHERE case_date=?", (d,)
        ).fetchone()
        return row["note"] if row else ""

    def save_note(self, d, note):
        self.conn.execute(
            "INSERT INTO daily_notes (case_date, note) VALUES (?,?) "
            "ON CONFLICT(case_date) DO UPDATE SET note=excluded.note",
            (d, note),
        )
        self.conn.commit()

    def notes_map(self):
        return {r["case_date"]: r["note"] for r in
                self.conn.execute("SELECT * FROM daily_notes").fetchall()}


# --------------------------------------------------------------------- app
class CaseTrackerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Daily Case Tracker")
        self.geometry("1160x800")
        self.minsize(820, 600)

        self.db = Database(DB_PATH)
        self.editing_id = None

        self.view_date = tk.StringVar(value=date.today().strftime(DATE_FMT))
        self.show_all = tk.BooleanVar(value=False)
        self.case_no = tk.StringVar()
        self.status = tk.StringVar(value=STATUSES[0])
        self.case_time = tk.StringVar(value=datetime.now().strftime("%H:%M"))
        self.positive = tk.BooleanVar(value=False)
        self.negative = tk.BooleanVar(value=False)
        self.poc = tk.BooleanVar(value=False)
        self.poc_only = tk.BooleanVar(value=False)
        self.search = tk.StringVar()

        self.stat_today = tk.StringVar()
        self.stat_day = tk.StringVar()
        self.stat_month = tk.StringVar()
        self.stat_closed = tk.StringVar()
        self.stat_queue = tk.StringVar()
        self.time_live = tk.BooleanVar(value=True)
        self.kpi_month = tk.StringVar(value=date.today().strftime("%Y-%m"))
        self.kpi_daily_var = tk.StringVar()
        self.kpi_rate_var = tk.StringVar()
        self.open_popups = set()
        self.rm_editing_id = None
        self.rm_kind = tk.StringVar(value=REMINDER_KINDS[0])
        self.rm_title = tk.StringVar()
        self.rm_case = tk.StringVar()
        self.rm_date = tk.StringVar(value=date.today().strftime(DATE_FMT))
        self.rm_time = tk.StringVar(value="09:00")
        self.rm_repeat = tk.StringVar(value=REPEATS[0])
        self.rm_notes = tk.StringVar()
        self.rm_show_done = tk.BooleanVar(value=False)
        self.queue_only = tk.BooleanVar(value=False)
        self.closed_search = tk.StringVar()
        self.cx_no = tk.StringVar()
        self.cx_date = tk.StringVar(value=date.today().strftime(DATE_FMT))
        self.cx_notes = tk.StringVar()
        self.hol_date = tk.StringVar()
        self.hol_name = tk.StringVar()
        self.stat_total = tk.StringVar()

        self._style()
        self._build()
        self.refresh()
        self._tick()

    # ------------------------------------------------------------ styling
    def _style(self):
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure("Stat.TLabel", font=("Segoe UI", 20, "bold"))
        s.configure("StatCap.TLabel", font=("Segoe UI", 9), foreground="#666")
        s.configure("Treeview", rowheight=24)
        s.configure("Accent.TButton", font=("Segoe UI", 10, "bold"))

    def color_button(self, parent, text, command, bg, fg="white", outlined=False):
        """A flat coloured button (plain tk.Button so the colours show)."""
        def shade(hex_color, factor):
            h = hex_color.lstrip("#")
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
            return "#%02x%02x%02x" % tuple(max(0, min(255, int(c * factor))) for c in (r, g, b))
        hover = "#e9e9e9" if bg == "white" else shade(bg, 0.85)
        btn = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                        activebackground=hover, activeforeground=fg,
                        font=("Segoe UI", 10, "bold"), padx=14, pady=5, cursor="hand2",
                        relief="solid" if outlined else "flat", bd=1 if outlined else 0,
                        highlightthickness=0)
        btn.bind("<Enter>", lambda _e: btn.config(bg=hover))
        btn.bind("<Leave>", lambda _e: btn.config(bg=bg))
        return btn

    # ----------------------------------------------------------------- UI
    def _build(self):
        # Stats bar
        bar = ttk.Frame(self, padding=(12, 10))
        bar.pack(fill="x")
        for i, (var, cap) in enumerate([
            (self.stat_today, "TODAY"),
            (self.stat_day, "SELECTED DAY"),
            (self.stat_month, "THIS MONTH"),
            (self.stat_total, "TOTAL (ALL TIME)"),
            (self.stat_closed, "CLOSED (ALL TIME)"),
            (self.stat_queue, "MY QUEUE (OPEN)"),
        ]):
            box = ttk.Frame(bar, padding=(0, 0, 24, 0))
            box.grid(row=0, column=i, sticky="w")
            ttk.Label(box, textvariable=var, style="Stat.TLabel").pack(anchor="w")
            ttk.Label(box, text=cap, style="StatCap.TLabel").pack(anchor="w")
        clock_box = ttk.Frame(bar, padding=(0, 0, 16, 0))
        clock_box.grid(row=0, column=7, sticky="e")
        self.clock_lbl = ttk.Label(clock_box, text="", style="Stat.TLabel")
        self.clock_lbl.pack(anchor="e")
        self.date_lbl = ttk.Label(clock_box, text="", style="StatCap.TLabel")
        self.date_lbl.pack(anchor="e")
        ttk.Button(bar, text="Export CSV", command=self.export_csv).grid(
            row=0, column=8, sticky="e")
        bar.columnconfigure(6, weight=1)

        self.banner = tk.Label(self, text="", anchor="w", padx=12, pady=6, cursor="hand2",
                               font=("Segoe UI", 10, "bold"), bg="#fff4d6", fg="#7a4b00")
        self.banner.pack(fill="x", padx=10, pady=(0, 8))
        self.banner.bind("<Button-1>", lambda _e: self.nb.select(self.tab_reminders))

        self.kpi_banner = tk.Label(self, text="", anchor="w", padx=12, pady=6, cursor="hand2",
                                   font=("Segoe UI", 10, "bold"), bg="#e6f0fb", fg="#1d3f72")
        self.kpi_banner.pack(fill="x", padx=10, pady=(0, 8))
        self.kpi_banner.bind("<Button-1>", lambda _e: self.nb.select(self.tab_kpi))

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.nb = nb

        self.tab_cases = ttk.Frame(nb, padding=10)
        self.tab_history = ttk.Frame(nb, padding=10)
        nb.add(self.tab_cases, text="  Cases  ")
        self.tab_monthly = ttk.Frame(nb, padding=10)
        self.tab_closed = ttk.Frame(nb, padding=10)
        nb.add(self.tab_closed, text="  Closed Cases  ")
        self.tab_handed = ttk.Frame(nb, padding=10)
        nb.add(self.tab_handed, text="  Handed Off  ")
        self.tab_reminders = ttk.Frame(nb, padding=10)
        nb.add(self.tab_reminders, text="  Reminders  ")
        self.tab_kpi = ttk.Frame(nb, padding=10)
        nb.add(self.tab_kpi, text="  KPI Tracker  ")
        nb.add(self.tab_history, text="  Daily History  ")
        nb.add(self.tab_monthly, text="  Monthly Report  ")
        self.tab_holidays = ttk.Frame(nb, padding=10)
        nb.add(self.tab_holidays, text="  Public Holidays  ")

        self._build_cases_tab()
        self._build_history_tab()
        self._build_monthly_tab()
        self._build_closed_tab()
        self._build_handed_tab()
        self._build_reminders_tab()
        self._build_kpi_tab()
        self._build_holidays_tab()

    def _build_cases_tab(self):
        t = self.tab_cases

        # Date navigation
        nav = ttk.Frame(t)
        nav.pack(fill="x", pady=(0, 8))
        ttk.Label(nav, text="Date:").pack(side="left")
        ttk.Button(nav, text="◀", width=3, command=lambda: self.shift_day(-1)).pack(side="left", padx=(6, 2))
        e = ttk.Entry(nav, textvariable=self.view_date, width=12, justify="center")
        e.pack(side="left")
        e.bind("<Return>", lambda _e: self.refresh())
        ttk.Button(nav, text="▶", width=3, command=lambda: self.shift_day(1)).pack(side="left", padx=(2, 6))
        ttk.Button(nav, text="Today", command=self.go_today).pack(side="left")
        ttk.Checkbutton(nav, text="Show all dates", variable=self.show_all,
                        command=self.refresh).pack(side="left", padx=(16, 8))
        ttk.Checkbutton(nav, text="POC only", variable=self.poc_only,
                        command=self.load_tree).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(nav, text="My queue only", variable=self.queue_only,
                        command=self.load_tree).pack(side="left", padx=(0, 16))
        ttk.Label(nav, text="Search:").pack(side="left")
        se = ttk.Entry(nav, textvariable=self.search, width=22)
        se.pack(side="left", padx=4)
        self.search.trace_add("write", lambda *_: self.load_tree())
        self.holiday_lbl = ttk.Label(nav, text="", foreground="#b45309",
                                     font=("Segoe UI", 9, "bold"))
        self.holiday_lbl.pack(side="left", padx=12)

        # Entry form
        form = ttk.LabelFrame(t, text="Log a case", padding=10)
        form.pack(fill="x")
        ttk.Label(form, text="Case #").grid(row=0, column=0, sticky="w")
        self.case_entry = ttk.Entry(form, textvariable=self.case_no, width=22)
        self.case_entry.grid(row=0, column=1, sticky="w", padx=(6, 20))
        self.case_entry.bind("<Return>", lambda _e: self.save_case())
        ttk.Label(form, text="Status").grid(row=0, column=2, sticky="w")
        ttk.Combobox(form, textvariable=self.status, values=STATUSES,
                     state="readonly", width=14).grid(row=0, column=3, sticky="w", padx=(6, 20))

        ttk.Label(form, text="Time (HH:MM)").grid(row=0, column=4, sticky="w")
        tframe = ttk.Frame(form)
        tframe.grid(row=0, column=5, sticky="w", padx=6)
        time_entry = ttk.Entry(tframe, textvariable=self.case_time, width=9, justify="center")
        time_entry.pack(side="left")
        time_entry.bind("<Key>", self.on_time_key)
        ttk.Button(tframe, text="Now", width=5, command=self.go_live).pack(side="left", padx=4)
        self.live_lbl = ttk.Label(tframe, text="", foreground="#2a7")
        self.live_lbl.pack(side="left")

        ttk.Label(form, text="Flags").grid(row=1, column=0, sticky="w", pady=(8, 0))
        fb = ttk.Frame(form)
        fb.grid(row=1, column=1, columnspan=5, sticky="w", padx=6, pady=(8, 0))
        ttk.Checkbutton(fb, text="POC case", variable=self.poc).pack(side="left")
        ttk.Checkbutton(fb, text="Positive feedback", variable=self.positive).pack(side="left", padx=16)
        ttk.Checkbutton(fb, text="Negative feedback", variable=self.negative).pack(side="left")

        ttk.Label(form, text="Summary / notes").grid(row=2, column=0, sticky="nw", pady=(8, 0))
        self.summary_txt = tk.Text(form, height=4, wrap="word", font=("Segoe UI", 10))
        self.summary_txt.grid(row=2, column=1, columnspan=5, sticky="ew", padx=6, pady=(8, 0))
        form.columnconfigure(5, weight=1)

        btns = ttk.Frame(form)
        btns.grid(row=3, column=1, columnspan=5, sticky="w", padx=6, pady=(8, 0))
        self.save_btn = self.color_button(btns, "Add case", self.save_case, "#e0a100")
        self.save_btn.pack(side="left")
        self.color_button(btns, "Clear", self.clear_form, "white", fg="black",
                          outlined=True).pack(side="left", padx=6)
        self.color_button(btns, "Mark as Closed", self.mark_closed,
                          "#2e9e4f").pack(side="left", padx=6)
        self.color_button(btns, "Hand off to TAM / Engineer", self.hand_off,
                          "#2b6fd6").pack(side="left", padx=6)
        self.color_button(btns, "Set reminder", self.reminder_for_case,
                          "#f07f1a").pack(side="left", padx=6)
        self.delete_btn = self.color_button(btns, "Delete selected", self.delete_case, "#d93838")
        self.delete_btn.pack(side="left", padx=6)

        # Case list
        list_frame = ttk.Frame(t)
        list_frame.pack(fill="both", expand=True, pady=10)
        cols = ("date", "time", "case", "poc", "status", "handed", "feedback", "summary")
        self.tree = ttk.Treeview(list_frame, columns=cols, show="headings", selectmode="browse")
        self.tree.tag_configure("poc", background="#fff2c2")
        self.tree.tag_configure("closed", background="#b9ecc0")
        self.tree.tag_configure("transferred", background="#cfe3ff")
        for c, w, txt in [("date", 90, "Date"), ("time", 70, "Time"),
                          ("case", 110, "Case #"), ("poc", 45, "POC"),
                          ("status", 85, "Status"), ("handed", 130, "Handed to"),
                          ("feedback", 100, "Feedback"), ("summary", 260, "Summary")]:
            self.tree.heading(c, text=txt)
            self.tree.column(c, width=w, anchor="w", stretch=(c == "summary"))
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)

        # Daily note
        note = ttk.LabelFrame(t, text="Daily note (end-of-day summary for the selected date)", padding=8)
        note.pack(fill="x")
        self.note_txt = tk.Text(note, height=4, wrap="word", font=("Segoe UI", 10))
        self.note_txt.pack(fill="x")
        row = ttk.Frame(note)
        row.pack(fill="x", pady=(6, 0))
        ttk.Button(row, text="Save daily note", command=self.save_note).pack(side="left")
        self.note_status = ttk.Label(row, text="", foreground="#2a7")
        self.note_status.pack(side="left", padx=10)

    def _build_history_tab(self):
        t = self.tab_history
        ttk.Label(t, text="Double-click a day to open it.").pack(anchor="w", pady=(0, 6))
        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True)
        cols = ("date", "count", "note")
        self.hist = ttk.Treeview(frame, columns=cols, show="headings")
        self.hist.heading("date", text="Date")
        self.hist.heading("count", text="Cases")
        self.hist.heading("note", text="Daily note")
        self.hist.column("date", width=110, stretch=False)
        self.hist.column("count", width=70, anchor="center", stretch=False)
        self.hist.column("note", width=600)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.hist.yview)
        self.hist.configure(yscrollcommand=sb.set)
        self.hist.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.hist.bind("<Double-1>", self.open_history_day)

    def _build_monthly_tab(self):
        t = self.tab_monthly
        top = ttk.Frame(t)
        top.pack(fill="x", pady=(0, 6))
        ttk.Label(top, text="Select a month to see its daily breakdown and status summary.").pack(side="left")
        ttk.Button(top, text="Export selected month (CSV)",
                   command=self.export_month).pack(side="right")

        mframe = ttk.Frame(t)
        mframe.pack(fill="x")
        cols = ("month", "count", "closed", "handed", "poc", "days", "avg", "pos", "neg")
        self.mtree = ttk.Treeview(mframe, columns=cols, show="headings",
                                  height=8, selectmode="browse")
        for c, w, txt in [("month", 120, "Month"), ("count", 85, "Total cases"),
                          ("closed", 70, "Closed"), ("handed", 80, "Handed off"),
                          ("poc", 75, "POC cases"),
                          ("days", 85, "Days worked"), ("avg", 75, "Avg / day"),
                          ("pos", 75, "Positive"), ("neg", 75, "Negative")]:
            self.mtree.heading(c, text=txt)
            self.mtree.column(c, width=w, anchor="center")
        sb = ttk.Scrollbar(mframe, orient="vertical", command=self.mtree.yview)
        self.mtree.configure(yscrollcommand=sb.set)
        self.mtree.pack(side="left", fill="x", expand=True)
        sb.pack(side="right", fill="y")
        self.mtree.bind("<<TreeviewSelect>>", self.on_month_select)

        self.month_status_lbl = ttk.Label(t, text="", font=("Segoe UI", 10, "bold"))
        self.month_status_lbl.pack(anchor="w", pady=(12, 4))

        dframe = ttk.Frame(t)
        dframe.pack(fill="both", expand=True)
        self.mdays = ttk.Treeview(dframe, columns=("date", "count", "note"), show="headings")
        self.mdays.heading("date", text="Date")
        self.mdays.heading("count", text="Cases")
        self.mdays.heading("note", text="Note")
        self.mdays.column("date", width=140, anchor="center")
        self.mdays.column("count", width=100, anchor="center")
        self.mdays.column("note", width=300, anchor="w")
        sb2 = ttk.Scrollbar(dframe, orient="vertical", command=self.mdays.yview)
        self.mdays.configure(yscrollcommand=sb2.set)
        self.mdays.pack(side="left", fill="both", expand=True)
        sb2.pack(side="right", fill="y")
        self.mdays.bind("<Double-1>", self.open_month_day)

    def load_monthly(self):
        keep = self.mtree.selection()
        self.mtree.delete(*self.mtree.get_children())
        for r in self.db.monthly():
            avg = r["work_n"] / r["days"] if r["days"] else 0
            label = datetime.strptime(r["m"], "%Y-%m").strftime("%B %Y")
            self.mtree.insert("", "end", iid=r["m"],
                              values=(label, r["n"], r["closed"], r["handed"], r["poc"],
                                      r["days"], f"{avg:.1f}", r["pos"], r["neg"]))
        if keep and self.mtree.exists(keep[0]):
            self.mtree.selection_set(keep[0])
        else:
            self.on_month_select()

    def on_month_select(self, _event=None):
        sel = self.mtree.selection()
        self.mdays.delete(*self.mdays.get_children())
        if not sel:
            self.month_status_lbl.config(text="")
            return
        m = sel[0]
        parts = [f"{r['status']}: {r['n']}" for r in self.db.month_status(m)]
        self.month_status_lbl.config(text="By status —  " + "   |   ".join(parts))
        hol = self.db.holiday_map()
        for r in self.db.month_days(m):
            note = f"Public holiday: {hol[r['case_date']]} (not counted as a working day)" \
                if r["case_date"] in hol else ""
            self.mdays.insert("", "end", values=(r["case_date"], r["n"], note))

    def open_month_day(self, _event=None):
        sel = self.mdays.selection()
        if not sel:
            return
        self.view_date.set(self.mdays.item(sel[0], "values")[0])
        self.show_all.set(False)
        self.nb.select(self.tab_cases)
        self.refresh()

    def export_month(self):
        sel = self.mtree.selection()
        m = sel[0] if sel else date.today().strftime("%Y-%m")
        rows = self.db.month_cases(m)
        if not rows:
            messagebox.showinfo("Export", f"No cases logged for {m}.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile=f"cases_{m}.csv")
        if not path:
            return
        notes = self.db.notes_map()
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Date", "Time", "Case #", "POC", "Status", "Closed on",
                        "Handed to", "Feedback", "Summary", "Daily note"])
            for r in rows:
                w.writerow([r["case_date"], r["case_time"], r["case_no"],
                            "Yes" if r["poc"] else "", r["status"], r["closed_at"] or "",
                            handed_text(r),
                            feedback_text(r), r["summary"],
                            notes.get(r["case_date"], "")])
            w.writerow([])
            w.writerow(["Total cases", len(rows)])
            w.writerow(["POC cases", sum(1 for r in rows if r["poc"])])
            w.writerow(["Closed cases", sum(1 for r in rows if r["status"] == "Closed")])
            w.writerow(["Handed off cases", sum(1 for r in rows if r["status"] == "Transferred")])
            w.writerow(["Positive feedback", sum(1 for r in rows if r["positive"])])
            w.writerow(["Negative feedback", sum(1 for r in rows if r["negative"])])
        messagebox.showinfo("Export", f"Exported {len(rows)} cases to:\n{path}")

    def _build_handed_tab(self):
        t = self.tab_handed
        top = ttk.Frame(t)
        top.pack(fill="x", pady=(0, 6))
        self.handed_lbl = ttk.Label(top, text="", font=("Segoe UI", 10, "bold"))
        self.handed_lbl.pack(side="left")
        ttk.Button(top, text="Export handed off (CSV)",
                   command=self.export_handed).pack(side="right")
        ttk.Button(top, text="Take back to my queue",
                   command=self.take_back).pack(side="right", padx=8)

        ttk.Label(t, foreground="#666",
                  text="Cases handed to a TAM or another engineer are no longer in your queue. "
                       "Double-click a case to open its day."
                  ).pack(anchor="w", pady=(0, 6))

        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True)
        cols = ("handed", "case", "role", "name", "opened", "note")
        self.htree2 = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        self.htree2.tag_configure("transferred", background="#cfe3ff")
        for c, w, txt in [("handed", 100, "Handed on"), ("case", 110, "Case #"),
                          ("role", 80, "Role"), ("name", 150, "Handed to"),
                          ("opened", 90, "Logged on"), ("note", 350, "Hand-off note")]:
            self.htree2.heading(c, text=txt)
            self.htree2.column(c, width=w, anchor="w", stretch=(c == "note"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.htree2.yview)
        self.htree2.configure(yscrollcommand=sb.set)
        self.htree2.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.htree2.bind("<Double-1>", self.open_handed_day)

    def load_handed(self):
        self.htree2.delete(*self.htree2.get_children())
        rows = self.db.handed_cases()
        counts = {}
        for r in rows:
            role = r["handed_role"] or "Other"
            counts[role] = counts.get(role, 0) + 1
            self.htree2.insert(
                "", "end", iid=str(r["id"]), tags=("transferred",),
                values=(r["handed_at"] or "", r["case_no"], r["handed_role"] or "",
                        r["handed_to"] or "", r["case_date"],
                        (r["handed_note"] or "").replace("\n", " ")))
        detail = "   (" + ", ".join(f"{k}: {v}" for k, v in counts.items()) + ")" if counts else ""
        self.handed_lbl.config(text=f"Handed off: {len(rows)}{detail}")

    def hand_off(self):
        cid = self.editing_id
        if not cid:
            messagebox.showinfo("Hand off", "Select a case in the list first.")
            return
        dlg = tk.Toplevel(self)
        dlg.title("Hand off case")
        dlg.transient(self)
        dlg.resizable(False, False)
        role = tk.StringVar(value=HANDOFF_ROLES[0])
        name = tk.StringVar()
        when = tk.StringVar(value=date.today().strftime(DATE_FMT))
        note = tk.StringVar()
        frm = ttk.Frame(dlg, padding=14)
        frm.pack()
        ttk.Label(frm, text=f"Case {self.case_no.get().strip()} is being taken by:",
                  font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=2,
                                                      sticky="w", pady=(0, 10))
        ttk.Label(frm, text="Role").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Combobox(frm, textvariable=role, values=HANDOFF_ROLES, state="readonly",
                     width=18).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(frm, text="Name").grid(row=2, column=0, sticky="w", pady=3)
        name_entry = ttk.Entry(frm, textvariable=name, width=28)
        name_entry.grid(row=2, column=1, padx=8)
        ttk.Label(frm, text="Handed on").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Entry(frm, textvariable=when, width=14).grid(row=3, column=1, sticky="w", padx=8)
        ttk.Label(frm, text="Note").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(frm, textvariable=note, width=28).grid(row=4, column=1, padx=8)

        result = {}

        def ok(_e=None):
            who = name.get().strip()
            if not who:
                messagebox.showwarning("Missing name", "Please enter who is taking the case.",
                                       parent=dlg)
                return
            try:
                d = datetime.strptime(when.get().strip(), DATE_FMT).strftime(DATE_FMT)
            except ValueError:
                messagebox.showerror("Invalid date", "Use the format YYYY-MM-DD.", parent=dlg)
                return
            result.update(role=role.get(), name=who, at=d, note=note.get().strip())
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=5, column=0, columnspan=2, pady=(12, 0), sticky="e")
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side="right")
        ttk.Button(btns, text="Hand off", style="Accent.TButton",
                   command=ok).pack(side="right", padx=8)
        dlg.bind("<Return>", ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.grab_set()
        name_entry.focus_set()
        self.wait_window(dlg)
        if not result:
            return

        # Save any edits in the form with the new status, then record who took it
        previous = self.status.get()
        self.status.set("Transferred")
        self.save_case()
        row = self.db.conn.execute("SELECT status FROM cases WHERE id=?", (cid,)).fetchone()
        if row and row["status"] == "Transferred":
            self.db.set_handoff(cid, result["role"], result["name"], result["at"], result["note"])
            self.refresh()
        else:
            self.status.set(previous)   # save was cancelled or failed validation

    def take_back(self):
        sel = self.htree2.selection()
        if not sel:
            messagebox.showinfo("Take back", "Select a handed-off case in the list first.")
            return
        if messagebox.askyesno("Take back", "Move this case back to your queue (status: In Progress)?"):
            self.db.take_back(int(sel[0]))
            self.clear_form()
            self.refresh()

    def open_handed_day(self, _event=None):
        sel = self.htree2.selection()
        if not sel:
            return
        row = self.db.conn.execute(
            "SELECT case_date FROM cases WHERE id=?", (int(sel[0]),)).fetchone()
        if not row:
            return
        self.view_date.set(row["case_date"])
        self.show_all.set(False)
        self.nb.select(self.tab_cases)
        self.refresh()
        if self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def export_handed(self):
        rows = self.db.handed_cases()
        if not rows:
            messagebox.showinfo("Export", "No handed-off cases yet.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile=f"handed_off_{date.today():%Y%m%d}.csv")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Handed on", "Case #", "Role", "Handed to", "Logged on", "Time",
                        "Hand-off note", "Summary"])
            for r in rows:
                w.writerow([r["handed_at"] or "", r["case_no"], r["handed_role"] or "",
                            r["handed_to"] or "", r["case_date"], r["case_time"],
                            r["handed_note"] or "", r["summary"]])
            w.writerow([])
            w.writerow(["Total handed off", len(rows)])
        messagebox.showinfo("Export", f"Exported {len(rows)} handed-off cases to:\n{path}")

    # ------------------------------------------------- live clock and live time
    def on_time_key(self, event):
        """Typing in the Time box stops it following the clock."""
        if event.keysym not in ("Tab", "ISO_Left_Tab", "Shift_L", "Shift_R", "Return"):
            self.time_live.set(False)

    def go_live(self):
        self.time_live.set(True)
        self.case_time.set(datetime.now().strftime("%H:%M:%S"))

    def _tick(self):
        """Runs every second: clock, live time, reminder banner and due reminders."""
        now = datetime.now()
        self.clock_lbl.config(text=now.strftime("%H:%M:%S"))
        self.date_lbl.config(text=now.strftime("%A, %d %B %Y"))
        following = self.time_live.get() and self.editing_id is None
        if following:
            self.case_time.set(now.strftime("%H:%M:%S"))
        self.live_lbl.config(text="● live" if following else "")
        try:
            for r in self.db.due_reminders(now.strftime(STAMP_FMT)):
                self.show_reminder_popup(r)
            self.update_banner(now)
            if now.second == 0:          # keep the KPI figures current (and roll over at midnight)
                self.load_kpi()
        except sqlite3.Error:
            pass
        self.after(1000, self._tick)

    # -------------------------------------------------------------- reminders
    def _build_reminders_tab(self):
        t = self.tab_reminders
        form = ttk.LabelFrame(t, text="Set up a reminder", padding=10)
        form.pack(fill="x")
        form.columnconfigure(3, weight=1)

        ttk.Label(form, text="Type").grid(row=0, column=0, sticky="w")
        ttk.Combobox(form, textvariable=self.rm_kind, values=REMINDER_KINDS,
                     state="readonly", width=14).grid(row=0, column=1, padx=(6, 16), sticky="w")
        ttk.Label(form, text="Title").grid(row=0, column=2, sticky="w")
        ttk.Entry(form, textvariable=self.rm_title).grid(
            row=0, column=3, columnspan=3, sticky="ew", padx=(6, 0))

        ttk.Label(form, text="Case # (optional)").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(form, textvariable=self.rm_case, width=16).grid(
            row=1, column=1, padx=(6, 16), pady=(8, 0), sticky="w")
        ttk.Label(form, text="Date").grid(row=1, column=2, sticky="w", pady=(8, 0))
        dframe = ttk.Frame(form)
        dframe.grid(row=1, column=3, sticky="w", padx=6, pady=(8, 0))
        ttk.Entry(dframe, textvariable=self.rm_date, width=12).pack(side="left")
        for label, days in [("Today", 0), ("Tomorrow", 1), ("+3 days", 3), ("+1 week", 7)]:
            ttk.Button(dframe, text=label, width=9,
                       command=lambda n=days: self.rm_date.set(
                           (date.today() + timedelta(days=n)).strftime(DATE_FMT))
                       ).pack(side="left", padx=(4, 0))
        ttk.Label(form, text="Time (HH:MM)").grid(row=1, column=4, sticky="w", pady=(8, 0))
        ttk.Entry(form, textvariable=self.rm_time, width=9, justify="center").grid(
            row=1, column=5, padx=6, pady=(8, 0), sticky="w")

        ttk.Label(form, text="Repeat").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Combobox(form, textvariable=self.rm_repeat, values=REPEATS, state="readonly",
                     width=18).grid(row=2, column=1, columnspan=2, padx=(6, 16),
                                    pady=(8, 0), sticky="w")
        ttk.Label(form, text="Notes").grid(row=2, column=3, sticky="w", pady=(8, 0), padx=6)
        ttk.Entry(form, textvariable=self.rm_notes).grid(
            row=2, column=4, columnspan=2, sticky="ew", pady=(8, 0))

        btns = ttk.Frame(form)
        btns.grid(row=3, column=0, columnspan=6, sticky="w", pady=(10, 0))
        self.rm_save_btn = ttk.Button(btns, text="Add reminder", style="Accent.TButton",
                                      command=self.save_reminder)
        self.rm_save_btn.pack(side="left")
        ttk.Button(btns, text="Clear", command=self.clear_reminder_form).pack(side="left", padx=6)
        ttk.Button(btns, text="Test popup + sound",
                   command=self.test_reminder).pack(side="left", padx=6)

        ttk.Label(t, foreground="#666", justify="left",
                  text="At the reminder time a popup appears on top of everything with a sound. "
                       "Snooze it for 5, 10 or 15 minutes, or dismiss it.\n"
                       "Dismissing a repeating reminder moves it to its next time. "
                       "Reminders missed while the app was closed pop up when you next open it."
                  ).pack(anchor="w", pady=(8, 6))

        top = ttk.Frame(t)
        top.pack(fill="x")
        ttk.Checkbutton(top, text="Show completed / cancelled", variable=self.rm_show_done,
                        command=self.load_reminders).pack(side="left")
        ttk.Button(top, text="Delete selected", command=self.delete_reminder).pack(side="right")
        ttk.Button(top, text="Cancel reminder (with reason)...",
                   command=self.cancel_reminder_ui).pack(side="right", padx=8)
        ttk.Button(top, text="Mark done / skip to next",
                   command=self.complete_reminder).pack(side="right")
        ttk.Button(top, text="Cancellation log",
                   command=self.show_cancel_log).pack(side="right", padx=8)

        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True, pady=(6, 0))
        cols = ("due", "title", "kind", "case", "repeat", "status", "reason", "notes")
        self.rtree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        self.rtree.tag_configure("overdue", background="#ffd6d6")
        self.rtree.tag_configure("done", foreground="#999")
        for c, w, txt in [("due", 130, "Next due"), ("title", 230, "Title"),
                          ("kind", 95, "Type"), ("case", 90, "Case #"),
                          ("repeat", 120, "Repeat"), ("status", 130, "Status"),
                          ("reason", 190, "Cancel reason"), ("notes", 200, "Notes")]:
            self.rtree.heading(c, text=txt)
            self.rtree.column(c, width=w, anchor="w", stretch=(c == "notes"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.rtree.yview)
        self.rtree.configure(yscrollcommand=sb.set)
        self.rtree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.rtree.bind("<<TreeviewSelect>>", self.on_reminder_select)
        self.clear_reminder_form()

    def load_reminders(self):
        self.rtree.delete(*self.rtree.get_children())
        now = datetime.now().strftime(STAMP_FMT)
        for r in self.db.reminders(self.rm_show_done.get()):
            if not r["active"]:
                status, tags = ("Cancelled" if r["cancelled_at"] else "Done"), ("done",)
            elif r["snooze_until"]:
                status, tags = f"Snoozed until {r['snooze_until'][11:16]}", ()
            else:
                status, tags = "Active", ()
            if r["active"] and r["eff"] <= now:
                tags = ("overdue",)
                status = "DUE NOW" if not r["snooze_until"] else status
            self.rtree.insert("", "end", iid=str(r["id"]), tags=tags,
                              values=(r["eff"][:16], r["title"], r["kind"], r["case_no"],
                                      r["repeat_rule"], status, r["cancel_reason"] or "",
                                      r["notes"] or ""))

    def clear_reminder_form(self):
        self.rm_editing_id = None
        self.rm_kind.set(REMINDER_KINDS[0])
        self.rm_title.set("")
        self.rm_case.set("")
        self.rm_date.set(date.today().strftime(DATE_FMT))
        self.rm_time.set((datetime.now() + timedelta(minutes=30)).strftime("%H:%M"))
        self.rm_repeat.set(REPEATS[0])
        self.rm_notes.set("")
        self.rm_save_btn.config(text="Add reminder")

    def on_reminder_select(self, _event=None):
        sel = self.rtree.selection()
        if not sel:
            return
        row = self.db.conn.execute("SELECT * FROM reminders WHERE id=?", (int(sel[0]),)).fetchone()
        if not row:
            return
        self.rm_editing_id = row["id"]
        self.rm_kind.set(row["kind"])
        self.rm_title.set(row["title"])
        self.rm_case.set(row["case_no"] or "")
        self.rm_date.set(row["next_due"][:10])
        self.rm_time.set(row["next_due"][11:16])
        self.rm_repeat.set(row["repeat_rule"])
        self.rm_notes.set(row["notes"] or "")
        self.rm_save_btn.config(text="Update reminder")

    def save_reminder(self):
        kind = self.rm_kind.get()
        case_no = self.rm_case.get().strip()
        title = self.rm_title.get().strip()
        if kind == "Case reminder" and not case_no:
            messagebox.showwarning("Missing case number",
                                   "Enter the case number for a case reminder.")
            return
        if not title:
            if case_no:
                title = f"Follow up on case {case_no}"
            else:
                messagebox.showwarning("Missing title", "Please enter a title for the reminder.")
                return
        t = parse_time(self.rm_time.get())
        if t is None:
            messagebox.showerror("Invalid time", "Use 24-hour format HH:MM, e.g. 14:30.")
            return
        try:
            d = datetime.strptime(self.rm_date.get().strip(), DATE_FMT)
        except ValueError:
            messagebox.showerror("Invalid date", "Use the format YYYY-MM-DD, e.g. 2026-12-10.")
            return
        stamp = f"{d:%Y-%m-%d} {t}" if len(t) == 8 else f"{d:%Y-%m-%d} {t}:00"
        due = datetime.strptime(stamp, STAMP_FMT)
        rule = self.rm_repeat.get()
        now = datetime.now()
        if due <= now:
            if rule == "Once":
                if not messagebox.askyesno(
                        "Time has passed",
                        "That time has already passed, so this reminder will pop up straight "
                        "away. Continue?"):
                    return
            else:   # repeating: start from the next occurrence
                due = next_occurrence(due, rule, now)
        stamp = due.strftime(STAMP_FMT)
        notes = self.rm_notes.get().strip()
        if self.rm_editing_id:
            self.db.update_reminder(self.rm_editing_id, kind, title, case_no, stamp, rule, notes)
        else:
            self.db.add_reminder(kind, title, case_no, stamp, rule, notes)
        self.clear_reminder_form()
        self.load_reminders()
        self.update_banner(datetime.now())

    def delete_reminder(self):
        sel = self.rtree.selection()
        if not sel:
            messagebox.showinfo("Delete", "Select a reminder in the list first.")
            return
        if messagebox.askyesno("Delete reminder", "Delete the selected reminder?"):
            self.db.delete_reminder(int(sel[0]))
            self.clear_reminder_form()
            self.load_reminders()
            self.update_banner(datetime.now())

    def complete_reminder(self):
        sel = self.rtree.selection()
        if not sel:
            messagebox.showinfo("Mark done", "Select a reminder in the list first.")
            return
        self.db.complete(int(sel[0]))
        self.clear_reminder_form()
        self.load_reminders()
        self.update_banner(datetime.now())

    def ask_cancel_reason(self, parent, title, repeating):
        """Ask why a reminder is being cancelled. Returns (reason, scope) or None."""
        dlg = tk.Toplevel(parent)
        dlg.title("Cancel reminder")
        dlg.transient(parent)
        dlg.resizable(False, False)
        dlg.attributes("-topmost", True)
        choice = tk.StringVar()
        detail = tk.StringVar()
        scope = tk.StringVar(value="series")
        frm = ttk.Frame(dlg, padding=16)
        frm.pack()
        ttk.Label(frm, text=f"Cancel: {title}", font=("Segoe UI", 11, "bold"),
                  wraplength=380, justify="left").pack(anchor="w")
        ttk.Label(frm, text="Reason (required)").pack(anchor="w", pady=(12, 2))
        combo = ttk.Combobox(frm, textvariable=choice, values=CANCEL_REASONS, width=38)
        combo.pack(anchor="w")
        ttk.Label(frm, text="More detail (optional)").pack(anchor="w", pady=(10, 2))
        ttk.Entry(frm, textvariable=detail, width=41).pack(anchor="w")
        if repeating:
            ttk.Label(frm, text="This reminder repeats:").pack(anchor="w", pady=(12, 2))
            ttk.Radiobutton(frm, text="Only this time (skip to the next one)",
                            variable=scope, value="once").pack(anchor="w")
            ttk.Radiobutton(frm, text="Stop all future reminders",
                            variable=scope, value="series").pack(anchor="w")

        result = {}

        def ok(_e=None):
            reason = choice.get().strip()
            extra = detail.get().strip()
            if not reason:
                messagebox.showwarning("Reason needed",
                                       "Please choose or type a reason.", parent=dlg)
                return
            if reason == "Other" and not extra:
                messagebox.showwarning("Reason needed",
                                       "Please add some detail for 'Other'.", parent=dlg)
                return
            result["reason"] = f"{reason} - {extra}" if extra else reason
            result["scope"] = scope.get()
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.pack(anchor="e", pady=(16, 0))
        ttk.Button(btns, text="Back", command=dlg.destroy).pack(side="right")
        self.color_button(btns, "Cancel reminder", ok, "#d93838").pack(side="right", padx=8)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        try:
            dlg.grab_set()
        except tk.TclError:
            pass
        combo.focus_set()
        self.wait_window(dlg)
        return (result["reason"], result["scope"]) if result else None

    def cancel_reminder_ui(self):
        sel = self.rtree.selection()
        if not sel:
            messagebox.showinfo("Cancel reminder", "Select a reminder in the list first.")
            return
        row = self.db.conn.execute("SELECT * FROM reminders WHERE id=?", (int(sel[0]),)).fetchone()
        if not row:
            return
        if not row["active"]:
            messagebox.showinfo("Cancel reminder", "That reminder is already finished.")
            return
        res = self.ask_cancel_reason(self, row["title"], row["repeat_rule"] != "Once")
        if not res:
            return
        self.db.cancel_reminder(row["id"], res[0], res[1])
        self.clear_reminder_form()
        self.load_reminders()
        self.update_banner(datetime.now())

    def show_cancel_log(self):
        rows = self.db.reminder_log_rows()
        dlg = tk.Toplevel(self)
        dlg.title("Cancellation log")
        dlg.geometry("820x360")
        ttk.Label(dlg, padding=(12, 10), font=("Segoe UI", 10, "bold"),
                  text=f"Cancelled or skipped reminders: {len(rows)}").pack(anchor="w")
        frame = ttk.Frame(dlg, padding=(12, 0, 12, 12))
        frame.pack(fill="both", expand=True)
        cols = ("when", "title", "case", "action", "due", "reason")
        tree = ttk.Treeview(frame, columns=cols, show="headings")
        for c, w, txt in [("when", 125, "Logged"), ("title", 190, "Reminder"),
                          ("case", 80, "Case #"), ("action", 80, "Action"),
                          ("due", 125, "Was due"), ("reason", 260, "Reason")]:
            tree.heading(c, text=txt)
            tree.column(c, width=w, anchor="w", stretch=(c == "reason"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for r in rows:
            tree.insert("", "end", values=(r["logged_at"][:16], r["title"], r["case_no"] or "",
                                           r["action"], (r["due"] or "")[:16], r["reason"]))

    def reminder_for_case(self):
        """Jump to the Reminders tab with the current case number filled in."""
        case_no = self.case_no.get().strip()
        if not case_no:
            messagebox.showinfo("Set reminder", "Enter or select a case first.")
            return
        self.clear_reminder_form()
        self.rm_kind.set("Case reminder")
        self.rm_case.set(case_no)
        self.rm_title.set(f"Update customer on case {case_no}")
        self.rm_date.set((date.today() + timedelta(days=1)).strftime(DATE_FMT))
        self.rm_time.set("09:00")
        self.nb.select(self.tab_reminders)

    def update_banner(self, now):
        r = self.db.next_reminder()
        if not r:
            self.banner.config(text="⏰  No upcoming reminders  (click to add one)",
                               bg="#eef2f5", fg="#556")
            return
        due = datetime.strptime(r["eff"], STAMP_FMT)
        secs = int((due - now).total_seconds())
        if secs <= 0:
            left, urgent = "DUE NOW", True
        else:
            days, rem = divmod(secs, 86400)
            hours, rem = divmod(rem, 3600)
            mins, s = divmod(rem, 60)
            if days:
                left = f"in {days}d {hours}h {mins}m"
            elif hours:
                left = f"in {hours}h {mins}m"
            else:
                left = f"in {mins}m {s:02d}s"
            urgent = secs <= 15 * 60
        label = r["title"] + (f"  (case {r['case_no']})" if r["case_no"] else "")
        self.banner.config(
            text=f"⏰  Next reminder:  {label}  —  {due:%a %d %b, %H:%M}  ({left})",
            bg="#ffd9d9" if urgent else "#fff4d6", fg="#8a1f1f" if urgent else "#7a4b00")

    def test_reminder(self):
        self.show_reminder_popup({
            "id": -1, "title": "Test reminder", "case_no": "",
            "eff": datetime.now().strftime(STAMP_FMT),
            "notes": "This is how your reminders will look and sound."})

    def play_sound(self):
        """Play an alert sound (Windows beep, macOS system sound, or terminal bell)."""
        def _play():
            try:
                import winsound
                for freq in (880, 1175, 880, 1175):
                    winsound.Beep(freq, 200)
                return
            except Exception:
                pass
            try:
                if sys.platform == "darwin":
                    subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], check=False)
                    return
            except Exception:
                pass
            try:
                self.bell()
            except Exception:
                pass
        threading.Thread(target=_play, daemon=True).start()

    def show_reminder_popup(self, r):
        rid = r["id"]
        if rid in self.open_popups:
            return
        self.open_popups.add(rid)
        try:
            self.deiconify()
            self.lift()
        except tk.TclError:
            pass

        win = tk.Toplevel(self)
        win.title("Reminder")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        box = ttk.Frame(win, padding=22)
        box.pack()
        ttk.Label(box, text="⏰  REMINDER", font=("Segoe UI", 11, "bold"),
                  foreground="#b45309").pack(anchor="w")
        ttk.Label(box, text=r["title"], font=("Segoe UI", 17, "bold"),
                  wraplength=440, justify="left").pack(anchor="w", pady=(6, 4))
        lines = []
        if r["case_no"]:
            lines.append(f"Case: {r['case_no']}")
        lines.append(f"Due: {r['eff'][:16]}")
        if r["notes"]:
            lines.append(r["notes"])
        ttk.Label(box, text="\n".join(lines), wraplength=440, justify="left").pack(anchor="w")
        ttk.Label(box, text="Snooze for:").pack(anchor="w", pady=(16, 4))
        row = ttk.Frame(box)
        row.pack(anchor="w")

        state = {"open": True}

        def close():
            state["open"] = False
            self.open_popups.discard(rid)
            try:
                win.destroy()
            except tk.TclError:
                pass
            self.load_reminders()
            self.update_banner(datetime.now())

        def snooze(minutes):
            if rid >= 0:
                until = datetime.now() + timedelta(minutes=minutes)
                self.db.snooze(rid, until.strftime(STAMP_FMT))
            close()

        def dismiss():
            if rid >= 0:
                self.db.complete(rid)
            close()

        for m in (5, 10, 15):
            ttk.Button(row, text=f"{m} min", width=8,
                       command=lambda m=m: snooze(m)).pack(side="left", padx=(0, 8))
        try:
            rule = r["repeat_rule"]
        except (KeyError, IndexError):
            rule = "Once"

        def cancel():
            res = self.ask_cancel_reason(win, r["title"], rule != "Once")
            if not res:
                return
            self.db.cancel_reminder(rid, res[0], res[1])
            close()

        bottom = ttk.Frame(box)
        bottom.pack(fill="x", pady=(16, 0))
        ttk.Button(bottom, text="Dismiss", style="Accent.TButton",
                   command=dismiss).pack(side="right")
        if rid >= 0:
            ttk.Button(bottom, text="Cancel reminder...",
                       command=cancel).pack(side="right", padx=8)
        ttk.Label(box, text="Closing this window snoozes the reminder for 5 minutes.",
                  foreground="#777").pack(anchor="w", pady=(10, 0))
        win.protocol("WM_DELETE_WINDOW", lambda: snooze(5))

        def beep_loop():
            if state["open"]:
                self.play_sound()
                win.after(6000, beep_loop)

        beep_loop()
        win.update_idletasks()
        offset = 30 * (len(self.open_popups) - 1)
        x = (win.winfo_screenwidth() - win.winfo_width()) // 2 + offset
        y = (win.winfo_screenheight() - win.winfo_height()) // 3 + offset
        win.geometry(f"+{x}+{y}")
        win.lift()
        win.focus_force()

    # ------------------------------------------------------------------- KPI
    def kpi_targets(self):
        """(minimum cases assigned per day, closed cases per working day)."""
        try:
            daily = max(1, int(float(self.db.get_setting("daily_target", DEFAULT_DAILY_TARGET))))
        except ValueError:
            daily = DEFAULT_DAILY_TARGET
        try:
            rate = float(self.db.get_setting("closed_per_day", DEFAULT_CLOSED_PER_DAY))
        except ValueError:
            rate = DEFAULT_CLOSED_PER_DAY
        return daily, rate

    def kpi_stats(self, month):
        """KPI figures for a month. Working days = days with at least one case logged,
        excluding the public holidays you listed."""
        assigned, closed = self.db.kpi_month(month)
        hol = self.db.holiday_map()
        daily_t, rate = self.kpi_targets()
        work = sorted(d for d in assigned if d not in hol)
        closed_total = sum(closed.values())
        target = rate * len(work)
        return {
            "assigned": assigned, "closed": closed, "hol": hol,
            "daily_t": daily_t, "rate": rate, "work": work,
            "days_met": sum(1 for d in work if assigned[d] >= daily_t),
            "assigned_total": sum(assigned[d] for d in work),
            "closed_total": closed_total, "target": target,
            "need": max(0, math.ceil(target - 1e-9) - closed_total),
        }

    def _build_kpi_tab(self):
        t = self.tab_kpi
        nav = ttk.Frame(t)
        nav.pack(fill="x", pady=(0, 8))
        ttk.Button(nav, text="◀", width=3, command=lambda: self.kpi_shift(-1)).pack(side="left")
        self.kpi_month_lbl = ttk.Label(nav, text="", font=("Segoe UI", 12, "bold"),
                                       width=18, anchor="center")
        self.kpi_month_lbl.pack(side="left", padx=6)
        ttk.Button(nav, text="▶", width=3, command=lambda: self.kpi_shift(1)).pack(side="left")
        ttk.Button(nav, text="This month",
                   command=lambda: (self.kpi_month.set(date.today().strftime("%Y-%m")),
                                    self.load_kpi())).pack(side="left", padx=12)

        cards = ttk.Frame(t)
        cards.pack(fill="x")
        cards.columnconfigure(0, weight=1)
        cards.columnconfigure(1, weight=1)

        self.kpi_card1 = ttk.LabelFrame(cards, text="Daily assigned - today", padding=12)
        self.kpi_card1.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.kpi_today_lbl = ttk.Label(self.kpi_card1, text="", style="Stat.TLabel")
        self.kpi_today_lbl.pack(anchor="w")
        self.kpi_today_bar = ttk.Progressbar(self.kpi_card1, maximum=100, length=300)
        self.kpi_today_bar.pack(anchor="w", fill="x", pady=6)
        self.kpi_today_msg = ttk.Label(self.kpi_card1, text="")
        self.kpi_today_msg.pack(anchor="w")

        self.kpi_card2 = ttk.LabelFrame(cards, text="Monthly closed", padding=12)
        self.kpi_card2.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        self.kpi_closed_lbl = ttk.Label(self.kpi_card2, text="", style="Stat.TLabel")
        self.kpi_closed_lbl.pack(anchor="w")
        self.kpi_closed_bar = ttk.Progressbar(self.kpi_card2, maximum=100, length=300)
        self.kpi_closed_bar.pack(anchor="w", fill="x", pady=6)
        self.kpi_closed_msg = ttk.Label(self.kpi_card2, text="")
        self.kpi_closed_msg.pack(anchor="w")

        self.kpi_summary_lbl = ttk.Label(t, text="", font=("Segoe UI", 10, "bold"))
        self.kpi_summary_lbl.pack(anchor="w", pady=(10, 4))

        tf = ttk.LabelFrame(t, text="Targets", padding=8)
        tf.pack(fill="x", pady=(0, 8))
        ttk.Label(tf, text="Minimum cases assigned per day").grid(row=0, column=0, sticky="w")
        ttk.Entry(tf, textvariable=self.kpi_daily_var, width=6,
                  justify="center").grid(row=0, column=1, padx=(6, 24))
        ttk.Label(tf, text="Closed cases per working day (monthly)").grid(row=0, column=2, sticky="w")
        ttk.Entry(tf, textvariable=self.kpi_rate_var, width=6,
                  justify="center").grid(row=0, column=3, padx=(6, 24))
        ttk.Button(tf, text="Save targets", command=self.save_kpi_targets).grid(row=0, column=4)

        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True)
        cols = ("date", "day", "assigned", "target", "result", "closed", "note")
        self.ktree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        self.ktree.tag_configure("met", background="#d9f2d9")
        self.ktree.tag_configure("missed", background="#ffe0e0")
        self.ktree.tag_configure("holiday", background="#ececec", foreground="#777")
        for c, w, txt in [("date", 100, "Date"), ("day", 90, "Day"), ("assigned", 80, "Assigned"),
                          ("target", 70, "Target"), ("result", 130, "Daily KPI"),
                          ("closed", 110, "Closed that day"), ("note", 330, "Note")]:
            self.ktree.heading(c, text=txt)
            self.ktree.column(c, width=w, anchor="w", stretch=(c == "note"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.ktree.yview)
        self.ktree.configure(yscrollcommand=sb.set)
        self.ktree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.ktree.bind("<Double-1>", self.open_kpi_day)

        ttk.Label(t, foreground="#666", justify="left",
                  text="Working days = days you logged at least one case, excluding public holidays "
                       "(add weekends there too). Closed cases count by the date they were closed, "
                       "including earlier cases added on the Closed tab."
                  ).pack(anchor="w", pady=(6, 0))

        daily_t, rate = self.kpi_targets()
        self.kpi_daily_var.set(str(daily_t))
        self.kpi_rate_var.set(f"{rate:g}")

    def kpi_shift(self, delta):
        y, m = (int(x) for x in self.kpi_month.get().split("-"))
        idx = y * 12 + (m - 1) + delta
        self.kpi_month.set(f"{idx // 12:04d}-{idx % 12 + 1:02d}")
        self.load_kpi()

    def save_kpi_targets(self):
        try:
            daily = int(float(self.kpi_daily_var.get().strip()))
            rate = float(self.kpi_rate_var.get().strip())
            if daily < 1 or rate <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid targets",
                                 "Enter a whole number (1 or more) for the daily minimum and a "
                                 "positive number for closed cases per day, e.g. 2.8.")
            return
        self.db.set_setting("daily_target", daily)
        self.db.set_setting("closed_per_day", rate)
        self.load_kpi()

    def open_kpi_day(self, _event=None):
        sel = self.ktree.selection()
        if not sel:
            return
        self.view_date.set(self.ktree.item(sel[0], "values")[0])
        self.show_all.set(False)
        self.nb.select(self.tab_cases)
        self.refresh()

    def load_kpi(self):
        today = date.today()
        tstr = today.strftime(DATE_FMT)
        now_month = today.strftime("%Y-%m")
        cur = self.kpi_stats(now_month)
        daily_t, rate = cur["daily_t"], cur["rate"]
        n_today = self.db.count(tstr)
        today_holiday = tstr in cur["hol"]
        today_met = n_today >= daily_t
        month_met = cur["closed_total"] >= cur["target"] - 1e-9

        # --- always-visible strip
        if today_holiday:
            today_txt = f"Today: public holiday ({n_today} logged, not counted)"
        else:
            today_txt = f"Today: {n_today}/{daily_t} assigned" + ("  ✔" if today_met else "")
        if not cur["work"]:
            month_txt = f"{today:%B} closed: {cur['closed_total']} (no working days logged yet)"
        else:
            month_txt = (f"{today:%B} closed: {cur['closed_total']}/{cur['target']:.1f} "
                         f"({rate:g} per working day, {len(cur['work'])} days)"
                         + ("  ✔" if month_met else f" - {cur['need']} more needed"))
        good = (today_met or today_holiday) and month_met
        self.kpi_banner.config(text=f"KPI   |   {today_txt}   |   {month_txt}",
                               bg="#dff3df" if good else "#e6f0fb",
                               fg="#1f5f2a" if good else "#1d3f72")

        # --- today card
        self.kpi_card1.config(text=f"Daily assigned - today (minimum {daily_t})")
        if today_holiday:
            self.kpi_today_lbl.config(text=f"{n_today} / {daily_t}", foreground="#777")
            self.kpi_today_msg.config(text="Today is a public holiday - not counted as a working day.")
        else:
            self.kpi_today_lbl.config(text=f"{n_today} / {daily_t}",
                                      foreground="#1f7a35" if today_met else "#b42318")
            self.kpi_today_msg.config(
                text="Daily target met" if today_met
                else f"{daily_t - n_today} more case(s) to reach {daily_t}")
        self.kpi_today_bar.config(value=min(100, 100 * n_today / daily_t))

        # --- selected month
        m = self.kpi_month.get()
        st = self.kpi_stats(m)
        try:
            self.kpi_month_lbl.config(text=datetime.strptime(m, "%Y-%m").strftime("%B %Y"))
        except ValueError:
            self.kpi_month_lbl.config(text=m)
        days = len(st["work"])
        met = st["closed_total"] >= st["target"] - 1e-9
        self.kpi_card2.config(text=f"Monthly closed ({st['rate']:g} per working day)")
        self.kpi_closed_lbl.config(text=f"{st['closed_total']} / {st['target']:.1f}",
                                   foreground="#1f7a35" if met else "#b42318")
        pct = 100 if st["target"] <= 0 else min(100, 100 * st["closed_total"] / st["target"])
        self.kpi_closed_bar.config(value=pct)
        avg = st["closed_total"] / days if days else 0
        self.kpi_closed_msg.config(
            text=(f"Target met - averaging {avg:.1f} closed per working day" if met
                  else f"{st['need']} more closed to hit target - averaging {avg:.1f} per working day"))
        self.kpi_summary_lbl.config(
            text=f"{days} working day(s)   |   Daily minimum met on {st['days_met']} of {days}   |   "
                 f"{st['assigned_total']} cases assigned   |   {st['closed_total']} closed")

        self.ktree.delete(*self.ktree.get_children())
        for d in sorted(set(st["assigned"]) | set(st["closed"]), reverse=True):
            n = st["assigned"].get(d, 0)
            c = st["closed"].get(d, 0)
            try:
                dayname = datetime.strptime(d, DATE_FMT).strftime("%A")
            except ValueError:
                dayname = ""
            if d in st["hol"]:
                result, tag, note = "Holiday", "holiday", \
                    f"{st['hol'][d]} - not counted as a working day"
            elif n == 0:
                result, tag, note = "No cases logged", "", "Not counted as a working day"
            elif n >= st["daily_t"]:
                result, tag, note = "Met", "met", ""
            else:
                result, tag, note = f"Short by {st['daily_t'] - n}", "missed", ""
            self.ktree.insert("", "end", iid=d, tags=(tag,) if tag else (),
                              values=(d, dayname, n, st["daily_t"], result, c, note))

    def _build_holidays_tab(self):
        t = self.tab_holidays
        ttk.Label(t, text="Dates listed here are public holidays. They are not counted as "
                          "working days in the Monthly Report (Days worked and Avg / day).\n"
                          "Cases you log on a holiday are still kept and included in the totals.",
                  foreground="#666", justify="left").pack(anchor="w", pady=(0, 10))

        form = ttk.LabelFrame(t, text="Add a public holiday", padding=10)
        form.pack(fill="x")
        ttk.Label(form, text="Date (YYYY-MM-DD)").grid(row=0, column=0, sticky="w")
        ttk.Entry(form, textvariable=self.hol_date, width=14).grid(row=0, column=1, padx=(6, 20))
        ttk.Label(form, text="Name").grid(row=0, column=2, sticky="w")
        e = ttk.Entry(form, textvariable=self.hol_name, width=30)
        e.grid(row=0, column=3, padx=(6, 20))
        e.bind("<Return>", lambda _e: self.add_holiday())
        ttk.Button(form, text="Add holiday", style="Accent.TButton",
                   command=self.add_holiday).grid(row=0, column=4)
        ttk.Button(form, text="Use selected Cases date",
                   command=lambda: self.hol_date.set(self.view_date.get())
                   ).grid(row=0, column=5, padx=10)

        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True, pady=10)
        self.htree = ttk.Treeview(frame, columns=("date", "day", "name", "cases"),
                                  show="headings", selectmode="browse")
        for c, w, txt in [("date", 110, "Date"), ("day", 100, "Day"),
                          ("name", 300, "Holiday"), ("cases", 110, "Cases logged")]:
            self.htree.heading(c, text=txt)
            self.htree.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.htree.yview)
        self.htree.configure(yscrollcommand=sb.set)
        self.htree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        ttk.Button(t, text="Delete selected holiday",
                   command=self.delete_holiday).pack(anchor="w")

    def load_holidays(self):
        self.htree.delete(*self.htree.get_children())
        for r in self.db.holidays():
            try:
                day = datetime.strptime(r["hol_date"], DATE_FMT).strftime("%A")
            except ValueError:
                day = ""
            self.htree.insert("", "end", iid=r["hol_date"],
                              values=(r["hol_date"], day, r["name"], self.db.count(r["hol_date"])))

    def add_holiday(self):
        try:
            d = datetime.strptime(self.hol_date.get().strip(), DATE_FMT).strftime(DATE_FMT)
        except ValueError:
            messagebox.showerror("Invalid date", "Use the format YYYY-MM-DD, e.g. 2026-12-25.")
            return
        self.db.add_holiday(d, self.hol_name.get().strip() or "Public holiday")
        self.hol_date.set("")
        self.hol_name.set("")
        self.refresh()

    def delete_holiday(self):
        sel = self.htree.selection()
        if not sel:
            messagebox.showinfo("Delete", "Select a holiday in the list first.")
            return
        if messagebox.askyesno("Delete holiday", f"Remove {sel[0]} from the holiday list?"):
            self.db.delete_holiday(sel[0])
            self.refresh()

    def _build_closed_tab(self):
        t = self.tab_closed
        top = ttk.Frame(t)
        top.pack(fill="x", pady=(0, 6))
        self.closed_lbl = ttk.Label(top, text="", font=("Segoe UI", 10, "bold"))
        self.closed_lbl.pack(side="left")
        ttk.Button(top, text="Export closed (CSV)",
                   command=self.export_closed).pack(side="right")
        ttk.Entry(top, textvariable=self.closed_search, width=22).pack(side="right", padx=(0, 8))
        ttk.Label(top, text="Search:").pack(side="right")
        self.closed_search.trace_add("write", lambda *_: self.load_closed())

        form = ttk.LabelFrame(t, text="Add a closed case by number", padding=10)
        form.pack(fill="x", pady=(0, 8))
        ttk.Label(form, text="Case #").grid(row=0, column=0, sticky="w")
        e = ttk.Entry(form, textvariable=self.cx_no, width=20)
        e.grid(row=0, column=1, padx=(6, 16))
        e.bind("<Return>", lambda _e: self.add_closed_case())
        ttk.Label(form, text="Closed on").grid(row=0, column=2, sticky="w")
        dframe = ttk.Frame(form)
        dframe.grid(row=0, column=3, padx=(6, 16))
        ttk.Entry(dframe, textvariable=self.cx_date, width=12).pack(side="left")
        ttk.Button(dframe, text="Today", width=6,
                   command=lambda: self.cx_date.set(date.today().strftime(DATE_FMT))
                   ).pack(side="left", padx=(4, 0))
        ttk.Label(form, text="Notes").grid(row=0, column=4, sticky="w")
        ttk.Entry(form, textvariable=self.cx_notes, width=30).grid(row=0, column=5, padx=(6, 16))
        ttk.Button(form, text="Add closed case", style="Accent.TButton",
                   command=self.add_closed_case).grid(row=0, column=6)
        ttk.Label(form, foreground="#666", justify="left",
                  text="If the case number is in your Cases tab, it is marked Closed there (green). "
                       "If not, it is saved here as an earlier case from before this app."
                  ).grid(row=1, column=0, columnspan=7, sticky="w", pady=(6, 0))

        hint = ttk.Frame(t)
        hint.pack(fill="x", pady=(0, 6))
        ttk.Label(hint, foreground="#666",
                  text="Double-click a case to open its day. To reopen a case, select it on the "
                       "Cases tab and change its status."
                  ).pack(side="left")
        ttk.Button(hint, text="Remove selected earlier case",
                   command=self.delete_closed_extra).pack(side="right")

        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True)
        cols = ("closed", "case", "source", "opened", "poc", "feedback", "summary")
        self.ctree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        self.ctree.tag_configure("closed", background="#b9ecc0")
        for c, w, txt in [("closed", 130, "Closed on"), ("case", 110, "Case #"),
                          ("source", 80, "Source"),
                          ("opened", 90, "Logged on"), ("poc", 50, "POC"),
                          ("feedback", 110, "Feedback"), ("summary", 330, "Summary / notes")]:
            self.ctree.heading(c, text=txt)
            self.ctree.column(c, width=w, anchor="w", stretch=(c == "summary"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.ctree.yview)
        self.ctree.configure(yscrollcommand=sb.set)
        self.ctree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.ctree.bind("<Double-1>", self.open_closed_day)

    def load_closed(self):
        self.ctree.delete(*self.ctree.get_children())
        term = self.closed_search.get().strip().lower()
        items = []
        for r in self.db.closed_cases():
            if term and term not in (r["case_no"] + " " + (r["summary"] or "")).lower():
                continue
            first = (r["summary"] or "").replace("\n", " ")
            if len(first) > 140:
                first = first[:137] + "..."
            items.append((r["closed_at"] or "", str(r["id"]),
                          (r["closed_at"] or "", r["case_no"], "In app", r["case_date"],
                           "POC" if r["poc"] else "", feedback_text(r), first)))
        for r in self.db.closed_extras():
            if term and term not in (r["case_no"] + " " + (r["notes"] or "")).lower():
                continue
            items.append((r["closed_date"], f"x{r['id']}",
                          (r["closed_date"], r["case_no"], "Earlier", "", "", "",
                           (r["notes"] or "").replace("\n", " "))))
        items.sort(key=lambda i: i[0], reverse=True)
        for _key, iid, values in items:
            self.ctree.insert("", "end", iid=iid, tags=("closed",), values=values)
        shown = len(items)
        total = self.db.count_closed()
        self.closed_lbl.config(
            text=f"Closed cases: {total}" + (f"  (showing {shown})" if shown != total else ""))

    def open_closed_day(self, _event=None):
        sel = self.ctree.selection()
        if not sel:
            return
        if sel[0].startswith("x"):   # earlier case: nothing logged in the Cases tab
            return
        row = self.db.conn.execute(
            "SELECT case_date FROM cases WHERE id=?", (int(sel[0]),)).fetchone()
        if not row:
            return
        self.view_date.set(row["case_date"])
        self.show_all.set(False)
        self.nb.select(self.tab_cases)
        self.refresh()
        if self.tree.exists(sel[0]):
            self.tree.selection_set(sel[0])

    def add_closed_case(self):
        no = self.cx_no.get().strip()
        if not no:
            messagebox.showwarning("Missing case number", "Please enter a case number.")
            return
        try:
            d = datetime.strptime(self.cx_date.get().strip(), DATE_FMT).strftime(DATE_FMT)
        except ValueError:
            messagebox.showerror("Invalid date", "Use the format YYYY-MM-DD, e.g. 2026-11-30.")
            return
        closed_at = f"{d} {datetime.now():%H:%M}"

        matches = self.db.find_cases(no)
        if matches:
            newly = [m["id"] for m in matches if m["status"] != "Closed"]
            if newly:
                self.db.close_cases(newly, closed_at)
                msg = (f"Case {no} was found in your Cases tab and is now marked Closed "
                       f"(shown in green there).")
            else:
                msg = f"Case {no} is in your Cases tab and was already marked Closed."
        else:
            if self.db.extra_exists(no):
                messagebox.showinfo("Already listed",
                                    f"Case {no} is already in your earlier closed cases.")
                return
            self.db.add_closed_extra(no, d, self.cx_notes.get().strip())
            msg = (f"Case {no} was not found in your Cases tab, so it was saved as an "
                   f"earlier closed case (from before this app).")

        self.cx_no.set("")
        self.cx_notes.set("")
        self.refresh()
        messagebox.showinfo("Closed case", msg)

    def delete_closed_extra(self):
        sel = self.ctree.selection()
        if not sel:
            messagebox.showinfo("Remove", "Select an earlier case in the list first.")
            return
        if not sel[0].startswith("x"):
            messagebox.showinfo(
                "Remove",
                "That case is in your Cases tab. To reopen it, select it there and "
                "change its status.")
            return
        if messagebox.askyesno("Remove", "Remove this earlier closed case from the list?"):
            self.db.delete_closed_extra(int(sel[0][1:]))
            self.refresh()

    def mark_closed(self):
        """Save the form with status Closed (updates the selected case, or logs a new closed one)."""
        self.status.set("Closed")
        self.save_case()

    def export_closed(self):
        rows = self.db.closed_cases()
        extras = self.db.closed_extras()
        if not rows and not extras:
            messagebox.showinfo("Export", "No closed cases yet.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile=f"closed_cases_{date.today():%Y%m%d}.csv")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Closed on", "Case #", "Source", "Logged on", "Time", "POC",
                        "Feedback", "Summary / notes"])
            for r in rows:
                w.writerow([r["closed_at"] or "", r["case_no"], "In app", r["case_date"],
                            r["case_time"], "Yes" if r["poc"] else "", feedback_text(r),
                            r["summary"]])
            for r in extras:
                w.writerow([r["closed_date"], r["case_no"], "Earlier", "", "", "", "",
                            r["notes"] or ""])
            w.writerow([])
            w.writerow(["Total closed cases", len(rows) + len(extras)])
        messagebox.showinfo("Export",
                            f"Exported {len(rows) + len(extras)} closed cases to:\n{path}")

    # ------------------------------------------------------------- helpers
    def valid_date(self):
        try:
            d = datetime.strptime(self.view_date.get().strip(), DATE_FMT).date()
            return d.strftime(DATE_FMT)
        except ValueError:
            messagebox.showerror("Invalid date", "Use the format YYYY-MM-DD, e.g. 2026-11-30.")
            return None

    def shift_day(self, delta):
        d = self.valid_date()
        if not d:
            return
        new = datetime.strptime(d, DATE_FMT).date() + timedelta(days=delta)
        self.view_date.set(new.strftime(DATE_FMT))
        self.show_all.set(False)
        self.refresh()

    def go_today(self):
        self.view_date.set(date.today().strftime(DATE_FMT))
        self.show_all.set(False)
        self.refresh()

    def clear_form(self):
        self.editing_id = None
        self.case_no.set("")
        self.status.set(STATUSES[0])
        self.time_live.set(True)
        self.case_time.set(datetime.now().strftime("%H:%M:%S"))
        self.positive.set(False)
        self.negative.set(False)
        self.poc.set(False)
        self.summary_txt.delete("1.0", "end")
        self.save_btn.config(text="Add case")
        self.tree.selection_remove(self.tree.selection())
        self.case_entry.focus_set()

    # ------------------------------------------------------------- actions
    def save_case(self):
        d = self.valid_date()
        if not d:
            return
        no = self.case_no.get().strip()
        if not no:
            messagebox.showwarning("Missing case number", "Please enter a case number.")
            return
        summary = self.summary_txt.get("1.0", "end-1c").strip()
        t = parse_time(self.case_time.get())
        if t is None:
            messagebox.showerror("Invalid time",
                                 "Use 24-hour format HH:MM or HH:MM:SS, e.g. 14:30.")
            return

        if self.db.exists(d, no, self.editing_id):
            if not messagebox.askyesno(
                "Duplicate",
                f"Case {no} is already logged on {d}.\nAdd it anyway?"):
                return

        if self.editing_id:
            self.db.update_case(self.editing_id, d, t, no, self.status.get(), summary,
                                self.positive.get(), self.negative.get(), self.poc.get())
        else:
            self.db.add_case(d, t, no, self.status.get(), summary,
                             self.positive.get(), self.negative.get(), self.poc.get())
        self.clear_form()
        self.refresh()

    def delete_case(self):
        if not self.editing_id:
            messagebox.showinfo("Delete", "Select a case in the list first.")
            return
        if messagebox.askyesno("Delete case", "Delete the selected case?"):
            self.db.delete_case(self.editing_id)
            self.clear_form()
            self.refresh()

    def on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        cid = int(sel[0])
        row = self.db.conn.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        if not row:
            return
        self.editing_id = cid
        self.case_no.set(row["case_no"])
        self.status.set(row["status"])
        self.time_live.set(False)
        self.case_time.set(row["case_time"] or "")
        self.positive.set(bool(row["positive"]))
        self.negative.set(bool(row["negative"]))
        self.poc.set(bool(row["poc"]))
        self.summary_txt.delete("1.0", "end")
        self.summary_txt.insert("1.0", row["summary"] or "")
        self.save_btn.config(text="Update case")

    def save_note(self):
        d = self.valid_date()
        if not d:
            return
        self.db.save_note(d, self.note_txt.get("1.0", "end-1c").strip())
        self.note_status.config(text="Saved ✓")
        self.after(2000, lambda: self.note_status.config(text=""))
        self.load_history()

    def open_history_day(self, _event=None):
        sel = self.hist.selection()
        if not sel:
            return
        self.view_date.set(self.hist.item(sel[0], "values")[0])
        self.show_all.set(False)
        self.nb.select(self.tab_cases)
        self.refresh()

    def export_csv(self):
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile=f"cases_{date.today():%Y%m%d}.csv")
        if not path:
            return
        notes = self.db.notes_map()
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Date", "Time", "Case #", "POC", "Status", "Closed on",
                        "Handed to", "Feedback", "Summary", "Daily note"])
            for r in self.db.cases_for(None):
                w.writerow([r["case_date"], r["case_time"], r["case_no"],
                            "Yes" if r["poc"] else "", r["status"], r["closed_at"] or "",
                            handed_text(r),
                            feedback_text(r), r["summary"],
                            notes.get(r["case_date"], "")])
        messagebox.showinfo("Export", f"Exported to:\n{path}")

    # ------------------------------------------------------------- refresh
    def refresh(self):
        d = self.valid_date()
        if not d:
            return
        hol_name = self.db.holiday_map().get(d)
        self.holiday_lbl.config(text=f"Public holiday: {hol_name}" if hol_name is not None else "")
        self.load_holidays()
        self.stat_today.set(str(self.db.count(date.today().strftime(DATE_FMT))))
        self.stat_day.set(str(self.db.count(d)))
        this_month = date.today().strftime("%Y-%m")
        self.stat_month.set(str(sum(r["n"] for r in self.db.monthly() if r["m"] == this_month)))
        self.stat_total.set(str(self.db.count()))
        self.stat_closed.set(str(self.db.count_closed()))
        self.stat_queue.set(str(self.db.count_queue()))
        self.load_tree()
        self.load_history()
        self.load_monthly()
        self.load_closed()
        self.load_handed()
        self.load_reminders()
        self.load_kpi()
        self.note_txt.delete("1.0", "end")
        self.note_txt.insert("1.0", self.db.get_note(d))

    def load_tree(self):
        d = self.valid_date()
        if not d:
            return
        self.tree.delete(*self.tree.get_children())
        term = self.search.get().strip().lower()
        rows = self.db.cases_for(None if self.show_all.get() else d)
        for r in rows:
            if self.poc_only.get() and not r["poc"]:
                continue
            if self.queue_only.get() and r["status"] in ("Closed", "Transferred"):
                continue
            if term and term not in (r["case_no"] + " " + (r["summary"] or "")).lower():
                continue
            first = (r["summary"] or "").replace("\n", " ")
            if len(first) > 140:
                first = first[:137] + "..."
            self.tree.insert("", "end", iid=str(r["id"]),
                             values=(r["case_date"], r["case_time"], r["case_no"],
                                     "POC" if r["poc"] else "", r["status"],
                                     handed_text(r), feedback_text(r), first),
                             tags=("closed",) if r["status"] == "Closed"
                             else ("transferred",) if r["status"] == "Transferred"
                             else (("poc",) if r["poc"] else ()))

    def load_history(self):
        self.hist.delete(*self.hist.get_children())
        notes = self.db.notes_map()
        for r in self.db.history():
            n = notes.get(r["case_date"], "").replace("\n", " ")
            self.hist.insert("", "end", values=(r["case_date"], r["n"], n[:200]))


if __name__ == "__main__":
    CaseTrackerApp().mainloop()
