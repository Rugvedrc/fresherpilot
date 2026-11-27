@echo off
rem FresherPilot supervisor (Nov 26 2026): runs the app and restarts it within 5 s if it ever exits or crashes
rem (python313.dll access violation killed it silently that day). To stop it for good: create logs\supervisor_stop, then end python.
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
:loop
if exist logs\supervisor_stop exit /b
python main.py >> logs\app_out.txt 2>> logs\app_err.txt
echo [%date% %time%] app exited with code %errorlevel%: restarting in 5 s>> logs\app_restarts.txt
timeout /t 5 /nobreak > nul
goto loop
