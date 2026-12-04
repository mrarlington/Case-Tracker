# Case Tracker
 
A lightweight desktop app for support engineers to log the cases they work each day, track daily and monthly KPIs, and never miss a follow-up.
 
Built with **Python and Tkinter**. It is a single file with no third-party dependencies, and everything is saved automatically to a local **SQLite** database.
 
<!-- Add a screenshot of the Cases tab here, e.g. ![Cases tab](docs/cases-tab.png) -->
 
---
 
## Features
 
| Area | What it does |
|------|--------------|
| **Cases** | Log a case with its number, date, time, status, notes/summary, and flags for **POC** and **positive / negative feedback**. Search, filter by date, POC only, or "My queue only". |
| **Live time** | A live clock sits in the top bar, and the Time field on the form follows it (to the second) until you type your own. |
| **Closed cases** | Closed cases are highlighted **green**. The Closed Cases tab lists them all, and you can add a closed case by number: if it exists in Cases it is marked closed there, otherwise it is saved as an earlier case from before you used the app. |
| **Hand-offs** | Hand a case to a **TAM**, another **engineer**, or someone else. It leaves your queue (highlighted **blue**) but stays in your records, and you can take it back. |
| **Reminders** | One-off or repeating reminders (daily, weekdays, weekly) for case follow-ups and meetings. A popup appears on top with a **sound** and **5 / 10 / 15 minute snooze**. Reminders can be cancelled **with a reason**, which is kept in a cancellation log. |
| **KPI Tracker** | Tracks a daily minimum of assigned cases (default **7**) and a monthly closed target (default **2.8 per working day**). Targets are editable. |
| **Reports** | Daily history with a daily note, a monthly report (totals, closed, handed off, POC, days worked, average per day, feedback), and CSV export. |
| **Public holidays** | Dates you list (including weekends, if you add them) are not counted as working days. |
 
---
 
## Requirements
 
- **Python 3.8+** (developed on Python 3.12)
- **Tkinter**, which ships with the standard Python installers for Windows and macOS. On Linux you may need to install it:
```bash
sudo apt install python3-tk      # Debian / Ubuntu
```
 
No `pip install` is needed.
 
## Getting started
 
```bash
git clone https://github.com/<your-username>/<your-repo>.git
cd <your-repo>
python case_tracker.py
```
 
On first run the app creates `cases.db` next to the script. If you already have a database from an earlier version of the app, it is upgraded automatically and your data is kept.
 
---
 
## Using the app
 
### Cases tab
1. Enter the **case number**, choose a **status**, and add a **summary / notes**.
2. Tick **POC case**, **Positive feedback** or **Negative feedback** if they apply.
3. Press **Add case** (or Enter in the case number box).
Click any case in the list to edit it, then press **Update case**.
 
| Button | Colour | Action |
|--------|--------|--------|
| Add case | Yellow | Save a new case or update the selected one |
| Clear | White | Reset the form |
| Mark as Closed | Green | Save the case as Closed and record when it was closed |
| Hand off to TAM / Engineer | Blue | Record who took the case; it leaves your queue |
| Set reminder | Orange | Open the Reminders tab pre-filled with this case |
| Delete selected | Red | Delete the selected case |
 
Row colours: **green** = closed, **blue** = handed off, **yellow** = POC.
 
### Closed Cases tab
Lists every closed case with a **Source** column: *In app* (from the Cases tab) or *Earlier* (entered by number). Use **Add a closed case by number** with the **Today** button for the date. Cases handed off or closed here still appear in your exports.
 
### Handed Off tab
Shows each case with the role, person, date and note. **Take back to my queue** sets it to *In Progress* again.
 
### Reminders tab
- Types: **Meeting**, **Case reminder**, **Other**
- Repeat: **Once**, **Daily**, **Weekdays (Mon-Fri)**, **Weekly**
- Quick date buttons: Today, Tomorrow, +3 days, +1 week
- At the due time a popup appears on top of other windows with a repeating sound. Choose **5 / 10 / 15 min** to snooze, **Dismiss**, or **Cancel reminder...**
- Closing the popup with the X snoozes it for 5 minutes, so a reminder is never lost by accident.
- Cancelling asks for a **reason** (chosen from a list or typed). For repeating reminders you can skip just this time or stop them all. The **Cancellation log** shows what was cancelled and why.
- A banner above the tabs always shows your next reminder with a countdown, and reminders missed while the app was closed pop up on the next launch.
> Reminders only fire while the app is running.
 
### KPI Tracker tab
| KPI | Default | How it is measured |
|-----|---------|--------------------|
| Daily assigned | At least **7** per working day | Cases logged on that date |
| Monthly closed | **2.8** x working days | Cases closed in that month, by the date they were closed (including earlier cases from the Closed tab) |
 
A **working day** is a day with at least one logged case, excluding the dates on the Public Holidays tab. The tab shows a month-by-month breakdown (green = target met, red = short), and a KPI strip under the reminder banner shows today's progress at all times. Change the two targets on the tab and press **Save targets**.
 
### Daily History, Monthly Report, Public Holidays
- **Daily History**: cases per day plus your end-of-day note.
- **Monthly Report**: per month: total cases, closed, handed off, POC, days worked, average per day, positive and negative feedback. Select a month for a day-by-day and by-status breakdown, and export it to CSV.
- **Public Holidays**: add `YYYY-MM-DD` dates with a name. They are excluded from *Days worked*, *Avg / day* and the KPI working-day count. Cases logged on those dates are still kept and counted in totals. To skip weekends, add those dates here too (for example named "Weekend").
### Exports
CSV export is available for all cases (top bar), a selected month (Monthly Report), closed cases, and handed-off cases.
 
---
 
## Data and privacy
 
All data lives in `cases.db` next to the script. Back it up by copying the file.
 
Tables: `cases`, `daily_notes`, `holidays`, `closed_extra`, `reminders`, `reminder_log`, `settings`.
 
**Do not commit your database to a public repository**, since it contains your case numbers and notes. Add this to a `.gitignore`:
 
```
cases.db
__pycache__/
```
 
## Platform notes
 
| Feature | Windows | macOS | Linux |
|---------|---------|-------|-------|
| Reminder sound | System beep | System sound (`afplay`) | Terminal bell |
| Coloured buttons | Yes | No (Tk ignores button colours on macOS) | Yes |
 
## Project structure
 
```
case_tracker.py   # the whole app (UI + SQLite layer)
cases.db          # created on first run (not committed)
README.md
```
 
## Roadmap ideas
 
- Optional Monday-to-Friday working-day mode for the KPI Tracker
- Reminder notifications while the app is minimised to the tray
- Import cases from CSV
- Charts for monthly KPI trends
## Contributing
 
Issues and pull requests are welcome. Please keep the app dependency-free (standard library only).
 
## License
 
Add your license here (for example MIT).
 
