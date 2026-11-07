@echo off
REM Apre la cartella dei log di GitQuick (solo per diagnosi/sviluppo).
if not exist "%APPDATA%\GitQuick\logs" mkdir "%APPDATA%\GitQuick\logs"
explorer "%APPDATA%\GitQuick\logs"
