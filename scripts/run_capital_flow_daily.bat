@echo off
REM GOT v5 Stage 2 - daily A-share stock capital-flow snapshot (THS batch).
REM Output: data\capital\stock_flow_daily\YYYY-MM-DD.csv (+ .meta.json, _failures\ on error).
REM The collector exits 0 on non-trading days, so a plain weekday schedule is safe.
REM
REM Register with Task Scheduler at 15:35 on weekdays (run as a user with network access):
REM   schtasks /Create /SC WEEKLY /D MON,TUE,WED,THU,FRI /TN "GOT Capital Flow Daily" ^
REM     /TR "E:\daily_stock_analysis\scripts\run_capital_flow_daily.bat" /ST 15:35
setlocal

cd /d E:\daily_stock_analysis
if not exist data\capital\logs mkdir data\capital\logs

"D:\ProgramData\miniconda3\envs\daily_stock_analysis\python.exe" scripts\collect_daily_stock_flow.py >> data\capital\logs\collect.log 2>&1

set "EXIT_CODE=%ERRORLEVEL%"
exit /b %EXIT_CODE%
