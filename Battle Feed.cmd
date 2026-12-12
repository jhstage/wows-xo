@echo off
rem Double-click to open the battle feed window. The minimized "Battle feed server"
rem window keeps it running; close that window to stop it.
cd /d "%~dp0"
start "Battle feed server" /min ".venv\Scripts\wows-advisor.exe" ui
