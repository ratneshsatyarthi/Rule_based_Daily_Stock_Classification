# Rule_based_Daily_Stock_Classification
A Python-based tool that processes daily “Higher Trade and Delivery Quantity” reports, normalizes noisy CSV exports, classifies stocks into technical signal categories, and generates date-wise PDF reports for analysis and backtesting.

## Signal Tracker (Higher Trade & Delivery Quantity)

### Summary
Signal Tracker processes daily *Higher Trade and Delivery Quantity* CSV exports, classifies stocks into Accumulation, Momentum, Overbought, and Oversold categories using fixed thresholds, and generates date-wise PDF reports. It also maintains an optional lifecycle tracker CSV for auditability and historical backtesting.

---

## Project Structure
```
Signal Tracker/
│  signal_tracker_final_updated.py
│  run_signal_tracker.bat
│  requirements.txt
│  README.md
├─ .trackerEnv/
├─ daily_data/
├─ reports/
└─ logs/
```

---

## Setup (Windows)

### 1. Create / Activate Virtual Environment
```powershell
python -m venv .trackerEnv
.\.trackerEnv\Scripts\Activate.ps1
```

### 2. Install Dependencies
```powershell
pip install -r requirements.txt
```

---

## Run

Basic run:
```powershell
.\.trackerEnv\Scripts\python.exe signal_tracker_final_updated.py
```

With options:
```powershell
.\.trackerEnv\Scripts\python.exe signal_tracker_final_updated.py   --data-folder daily_data   --output-folder reports   --save-tracker   --verbose
```

### CLI Options
- `--data-folder` : Input CSV folder (default: `daily_data`)
- `--output-folder` : PDF output folder (default: `reports`)
- `--pattern` : Filename pattern (default: `HigherTradeandDeliveryQuantity_*.csv`)
- `--save-tracker` : Export lifecycle tracker CSV
- `--verbose` : Verbose logging

---

## Outputs
- **PDF Reports**: One per trading date in `reports/`
- **Lifecycle Tracker (optional)**: `reports/signal_tracker_lifecycle.csv`

---

## Notes
- Script is defensive against messy CSV exports (encoding, headers, delimiters).
- Rolling baseline (5 days) is used when delivery/trade multiples are missing.
- For Windows Unicode safety, run Python in UTF‑8 mode (batch file recommended).
