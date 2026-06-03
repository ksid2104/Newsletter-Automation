@echo off
REM ============================================================
REM Financial Intelligence Agent - Windows Task Scheduler Wrapper
REM Runs the daily market brief at 9:30 AM on weekdays
REM ============================================================

cd /d "%USERPROFILE%\financial-intelligence-agent"

REM Skip weekends (the Python script also checks, this is belt-and-suspenders)
for /f %%A in ('powershell -NoProfile -Command "([int][System.DayOfWeek][System.DateTime]::Now.DayOfWeek)"') do set DAY=%%A
if %DAY% EQU 0 exit /b 0
if %DAY% EQU 6 exit /b 0

REM Ensure logs directory exists
if not exist logs mkdir logs

REM Run the Python script
REM stdout AND stderr go to today's log file (the script also logs internally)
for /f "tokens=2-4 delims=/ " %%a in ('date /t') do (set mydate=%%c%%a%%b)
python run_daily_brief.py >> logs\scheduler_%mydate%.log 2>&1

REM Log completion timestamp
echo [%date% %time%] Brief execution completed (exit code %ERRORLEVEL%) >> logs\scheduler.log
