# Courier transaction upload

A web page that loads `ReportExcel.xls` reports into a MySQL table and searches them.

## Set up (Windows, once)

Needs Python 3.10 or newer. In a terminal inside this folder:

```
python -m venv venv
venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Open `.env` and enter your MySQL details. The database must already exist. The
MySQL user needs CREATE, SELECT, INSERT and UPDATE permission on it.

## Run

```
venv\Scripts\python app.py
```

Open http://127.0.0.1:8090, choose one or more reports, check the preview,
then confirm. **Search shipments** shows everything saved, with search and dates.
If that port is busy too, change `APP_PORT` in `.env` and restart.

## How it works

- The first upload creates the table `courier_transactions` (change `DB_TABLE`
  in `.env` for another name). No other table is touched.
- An AWB No. already in the table is skipped and its row is not changed.
- If an AWB No. is in several files of one upload, the newest report is used.
- A file that cannot be read is left out and named; the others can still be uploaded.
- An upload is all or nothing: if MySQL reports an error, no rows are saved.
- Undelivered shipments with no time and no receiver get an empty delivery date.
- Impossible delivery times, such as 1460, are saved as empty and listed in the preview.
- Invalid rows (no AWB No., bad date or number) are listed and not uploaded.

The page has no login and opens only on the computer that runs it. Do not put it
on a server without adding one.
