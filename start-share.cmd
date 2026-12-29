@echo off
rem Starts everything, including the Cloudflare tunnel, and prints the link to share.
rem Same as: start-all.cmd -Share
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-all.ps1" -Share %*
pause
