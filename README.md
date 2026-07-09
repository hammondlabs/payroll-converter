# Payroll Converter

Local Streamlit tool for payroll data conversion. Two tools live in one app:

1. **Square → BambooHR** (`views/square_to_bamboo.py`) — converts Square timecard/tips exports into
   BambooHR import CSVs.
2. **BambooHR → Journal Entries** (`views/journal_entries.py`) — converts a BambooHR payroll export into
   QBO intercompany journal entries, allocating wages/taxes/benefits/401k across entities and locations
   with intercompany due-to/due-from lines. Config lives as editable JSON in `config/journal/`
   (`rules.json`, `locations.json`, `accounts.json`) and can be reviewed/overridden in the app.

`app.py` is the entry point and hosts the sidebar navigation between the two tools.

## Square → BambooHR

## Inputs

- Square timecards export: `Staff > Team > Time Tracking > Timecards > Export Shifts`
- Square team sales export: `Reports > Sales > Team Sales > Download CSV`
- Optional Bamboo hours template CSV
- Optional Bamboo one-time extra pay template CSV

## Outputs

- Bamboo hours import CSV
- Bamboo one-time extra pay CSV
- Validation report CSV
- Optional review workbook XLSX

## Windows setup

1. Install Python 3.11 or newer from <https://www.python.org/downloads/windows/>.
2. Double-click `setup.bat`.
3. Double-click `run.bat`.
4. The app opens in a local browser window.

## Windows executable build

Build the executable on a Windows machine. PyInstaller does not cross-compile a
Windows `.exe` from macOS or Linux.

1. Install Python 3.11 or newer from <https://www.python.org/downloads/windows/>.
2. Double-click `build_windows_exe.bat`.
3. Wait for the tests and packaging step to finish.
4. Share `dist\Payroll Converter.exe` with the payroll admin.

The executable starts a local Streamlit app and opens it in the user's browser.
The first launch may take a little longer because the one-file executable
unpacks itself into a temporary folder.

## Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest
streamlit run app.py
```

## Notes

- Payroll data is processed locally.
- The overtime multiplier defaults to `1.5`.
- Employee numbers for the tips export are matched from the Square hours export by normalized employee name.
- If duplicate names map to different employee numbers, the converter raises a validation error.
- If `Untracked Employees` in the tips export has a non-zero value, the converter raises a validation error.
