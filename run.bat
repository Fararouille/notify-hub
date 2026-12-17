@echo off
echo ========================================
echo  Notify Hub - Starting Server
echo ========================================
cd /d "%~dp0"
if not exist "venv" (
    echo Creating virtual environment...
    python -m venv venv
)
call venv\Scripts\activate.bat
pip install -r requirements.txt -q
echo.
echo API Docs:       http://localhost:8000/docs
echo Health:         http://localhost:8000/health
echo Subscriptions:  http://localhost:8000/subscriptions
echo Deliveries:     http://localhost:8000/deliveries
echo.
echo Seeding demo data...
python seed_demo.py
echo.
python main.py
