# Case Tracker: a quick overview
 
**What it is:** a desktop app for support engineers to log the cases they work each day, track their targets and stay on top of follow-ups. It's a single Python file (`case_tracker.py`) using Tkinter, and it saves everything automatically to a local SQLite file (`cases.db`) next to the script.
 
**To run it:** Python 3 with Tkinter, then `python case_tracker.py`. There's nothing else to install.
 
## Main tabs
 
- **Cases:** log a case with its number, status, time, notes, and flags for POC and positive or negative feedback. Closed cases show green and handed-off cases show blue. Buttons cover Mark as Closed, Hand off to TAM / Engineer, and Set reminder.
- **Closed Cases:** every closed case. You can also add a case by number. If it exists in Cases it's marked closed there, and if not it's saved as an earlier case from before the app.
- **Handed Off:** cases taken by a TAM or another engineer. They leave your queue but stay in your records, and you can take one back.
- **Reminders:** one-off or repeating reminders (daily, weekdays, weekly) for case follow-ups and meetings. They pop up on top with a sound and 5, 10 and 15 minute snooze, and can be cancelled with a reason that goes into a log.
- **KPI Tracker:** compares you against a daily minimum of 7 assigned cases and a monthly closed target of 2.8 per working day. The targets can be changed.
- **Daily History, Monthly Report and Public Holidays:** daily counts, monthly totals and averages, and a list of dates (including weekends if you add them) that aren't counted as working days.
## Always visible
 
A live clock, top-bar counters (today, month, closed, queue), a banner with your next reminder, and a KPI strip showing today's progress and the month's closed target.
 
## Good to know
 
- **Working days** are days with at least one case logged, minus the holidays you list.
- **CSV export** is available for all cases, a single month, closed cases and handed-off cases.
- **Backups:** keep a copy of `cases.db`, since it holds all your data.
- **Reminders** only fire while the app is running.
 
