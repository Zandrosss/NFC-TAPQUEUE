# TapQueue MVP

TapQueue is a simple proof-of-concept queue system for walk-in businesses. Customers can join a queue from a business page by tapping their mobile device to an NFC Chip, see their position and wait time, and employees can manage the current line from a dashboard.

## Features implemented

- Customer join page at /business/<slug>
- Queue confirmation page with position and estimated wait time
- Employee login at /employee/login
- Employee dashboard with Call Next Customer, Remove Customer, and Complete Service actions
- SQLite database with businesses, customers, queue entries, and employees tables
- Simple JSON API routes for queue viewing and updates
- Twilio SMS integration support with a preview fallback when credentials are not configured

## Project structure

```text
TapQueue/
├── app.py
├── requirements.txt
├── README.md
├── templates/
│   ├── base.html
│   ├── queue_join.html
│   ├── queue_confirm.html
│   ├── employee_login.html
│   └── employee_dashboard.html
└── static/
    └── style.css
```

## Install dependencies

```bash
cd "c:\Users\09zd2\Downloads\NFC TAPQUEUE"
pip install -r requirements.txt
```

## Run locally

```bash
cd "c:\Users\09zd2\Downloads\NFC TAPQUEUE"
python app.py
```

Open:

- Customer page: http://127.0.0.1:5000/business/demo-business
- Employee login: http://127.0.0.1:5000/employee/login

## Demo login

- Email: manager@demo-business.com
- Password: password123

## Twilio SMS setup

To enable real SMS delivery, set these environment variables before running the app:

```bash
set TWILIO_ACCOUNT_SID=your_account_sid
set TWILIO_AUTH_TOKEN=your_auth_token
set TWILIO_PHONE_NUMBER=your_twilio_number
```

If the values are not set, the app will print a preview message to the console instead of sending a real SMS.

## Code overview

- app.py: Flask app, SQLite schema, seed data, queue logic, templates, and API routes
- templates/: HTML pages for the customer queue, confirmation page, employee login, and dashboard
- static/style.css: basic styling for the MVP

This first version stays intentionally simple and focuses on proving the queue concept end to end.
