# **\[Prompt-Ready\] Compact PRD: Automatic BOT Exchange Rate App**

## **1\. Tech Stack & Architecture**

* **Backend:** Python Flask (Single-File app.py containing routing, scheduler, and DB operations).  
* **Database:** SQLite3 (exchange\_rate\_system.db).  
* **Frontend:** Tailwind CSS, FontAwesome Icons, Chart.js (rendered inside Flask using inline string templates).  
* **Auth:** Session-based authentication with werkzeug.security (hash password).  
* **API Connection:** BOT Open API (Daily Average Exchange Rate v2).

## **2\. Database Schema (SQLite)**

\-- 1\. Users  
CREATE TABLE IF NOT EXISTS users (  
    id INTEGER PRIMARY KEY AUTOINCREMENT,  
    username TEXT UNIQUE NOT NULL,  
    password\_hash TEXT NOT NULL,  
    created\_at TIMESTAMP DEFAULT CURRENT\_TIMESTAMP  
);

\-- 2\. Exchange Rates  
CREATE TABLE IF NOT EXISTS exchange\_rates (  
    id INTEGER PRIMARY KEY AUTOINCREMENT,  
    period TEXT NOT NULL,             \-- YYYY-MM-DD  
    currency\_id TEXT NOT NULL,        \-- e.g., USD  
    currency\_name\_th TEXT,  
    currency\_name\_en TEXT,  
    buying\_sight REAL,  
    buying\_transfer REAL,  
    selling REAL,  
    mid\_rate REAL,                    \-- (buying\_transfer \+ selling) / 2  
    sync\_type TEXT,                   \-- 'REAL' (no 'MOCK' allowed on failure)  
    created\_at TIMESTAMP DEFAULT CURRENT\_TIMESTAMP,  
    UNIQUE(period, currency\_id) ON CONFLICT REPLACE  
);

\-- 3\. Sync Logs  
CREATE TABLE IF NOT EXISTS sync\_logs (  
    id INTEGER PRIMARY KEY AUTOINCREMENT,  
    timestamp TIMESTAMP DEFAULT CURRENT\_TIMESTAMP,  
    target\_date TEXT NOT NULL,        \-- YYYY-MM-DD  
    sync\_mode TEXT NOT NULL,          \-- 'AUTO\_SCHEDULER' or 'MANUAL'  
    status TEXT NOT NULL,             \-- 'SUCCESS' or 'ERROR'  
    message TEXT                      \-- Error trace or success row count  
);

\-- 4\. Settings  
CREATE TABLE IF NOT EXISTS settings (  
    key TEXT PRIMARY KEY,  
    value TEXT  
);

## **3\. Core Features & Business Logic**

### **3.1 User Authentication**

* Routes: /register (Validation: password \>= 6 chars, unique user) and /login.  
* Guard Middleware: Check if user session exists (@app.before\_request) for all endpoints except auth pages.

### **3.2 Background Sync (Scheduler Thread)**

* Runs as a daemon thread in Flask.  
* Checks time every 30 seconds; triggers sync at **06:00 AM** daily.

### **3.3 API Integration & Manual Trigger**

* Base URL: https://apigw1.bot.or.th/bot/public/stat-exchange-rate/v2/daily\_avg\_exg\_rate/  
* Header requirement: X-IBM-Client-Id (saved and read from settings table).  
* Endpoint /sync/manual accepts sync\_date (YYYY-MM-DD) and triggers instant sync.

### **3.4 Strict Error Handling & Sync Logging (No-Mock Rule)**

* Every sync task (Auto or Manual) **MUST** run within a try-except block.  
* **If API connection fails, returns error status, or Client ID is missing:**  
  1. **Do NOT generate mock data** (stop the database insertion for exchange rates).  
  2. Write an ERROR log into sync\_logs with a descriptive message/exception traceback.  
  3. Raise flash alert (red banner) to the user on the dashboard.  
* **If sync is successful:**  
  1. Insert/Update actual data in exchange\_rates (set sync\_type \= 'REAL').  
  2. Write a SUCCESS log into sync\_logs stating the number of records retrieved.

## **4\. UI & Dashboard Layout**

* **Indigo Color Palette** (Premium/Professional design).  
* **Top Area:** Statistics counts (Total rates, Real rates count, Last sync log status).  
* **Control Card:** Input for X-IBM-Client-Id (Save btn) \+ Manual date selector with "Sync Now" button.  
* **Analytics Card:** Interactive Line Chart (Chart.js) showing daily fluctuation of the selected currency's mid\_rate.  
* **Sync Logs Table:** Displays recent operations from sync\_logs (Columns: Timestamp, Target Date, Mode, Status, Detail Message) with status badge colors.  
* **Rates Table:** Displays data from exchange\_rates with filter parameters: start\_date, end\_date, and search query (by currency ID or name).