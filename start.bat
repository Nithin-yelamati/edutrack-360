@echo off
cd /d "%~dp0"
if not exist venv (py -m venv venv || python -m venv venv)
call venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt || goto :fail
python manage.py migrate -v 0 || goto :fail
python manage.py seed_demo || goto :fail
echo.
echo Open http://127.0.0.1:8000 in your browser. Close this window to stop the site.
start "" http://127.0.0.1:8000
python manage.py runserver
goto :eof
:fail
echo Something went wrong. Read the message above. Python 3.10 or newer must be installed.
pause
