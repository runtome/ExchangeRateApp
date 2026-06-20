# BOT Exchange Rate App

A single-file Flask web application that automatically fetches daily average exchange rates from the **Bank of Thailand (BOT) Open API v2**, stores them in SQLite, and presents them through an indigo-themed dashboard.

## Features

- **Auto Sync** — background scheduler fetches rates every day at 06:00 AM
- **Manual Sync** — trigger a sync for any specific date on demand
- **Interactive Chart** — Chart.js line chart showing mid-rate trends per currency
- **Filterable Rates Table** — search by currency code or name, filter by date range
- **Sync Logs** — full history of every sync operation with status and error details
- **User Authentication** — session-based login with hashed passwords

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python Flask (single-file) |
| Database | SQLite3 |
| Frontend | Tailwind CSS, FontAwesome, Chart.js (all via CDN) |
| Auth | werkzeug.security (bcrypt hashing) |
| API | BOT Open API — Daily Average Exchange Rate v2 |

## Prerequisites

- Python 3.8+
- A BOT Open API Client ID from the [BOT Developer Portal](https://apiportal.bot.or.th/)

## Installation

```bash
# Clone the repository
git clone https://github.com/your-username/ExchangeRateApp.git
cd ExchangeRateApp

# Create and activate a virtual environment (recommended)
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # macOS / Linux

# Install dependencies
pip install -r requirements.txt
```

## Running the App

```bash
python app.py
```

The app starts at `http://localhost:5000`. The SQLite database (`exchange_rate_system.db`) is created automatically on first run.

## First-Time Setup

1. Open `http://localhost:5000/register` and create an account.
2. Log in at `http://localhost:5000/login`.
3. In the **Control Panel**, paste your **X-IBM-Client-Id** and click **Save**.
4. Select today's date and click **Sync Now** to fetch the latest rates.

## Project Structure

```
ExchangeRateApp/
├── app.py              # Entire application (routes, scheduler, templates)
├── requirements.txt    # Python dependencies
├── .gitignore
└── README.md
```

The database file `exchange_rate_system.db` is created at runtime and excluded from version control.

## Database Schema

| Table | Purpose |
|---|---|
| `users` | Login credentials (hashed passwords) |
| `exchange_rates` | Daily rates per currency (`UNIQUE` on period + currency_id) |
| `sync_logs` | History of every auto and manual sync |
| `settings` | Key-value store for API Client ID and scheduler state |

## API Reference

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Main dashboard |
| `/login` | GET / POST | User login |
| `/register` | GET / POST | User registration |
| `/logout` | GET | Clear session |
| `/settings/client-id` | POST | Save X-IBM-Client-Id |
| `/sync/manual` | POST | Trigger sync for a date |
| `/api/chart-data` | GET | Mid-rate time series for Chart.js |
| `/api/rates` | GET | Paginated, filterable exchange rates |

## Environment Notes

- The auto-scheduler fires once per day at **06:00 AM** (server local time).
- If the BOT API returns no data for a date (weekend, public holiday, or future date), an **ERROR** is logged — no mock or placeholder data is ever inserted.
- Restarting the app after 06:00 AM will re-trigger the daily sync for today (safe — duplicate records are replaced via `ON CONFLICT REPLACE`).
