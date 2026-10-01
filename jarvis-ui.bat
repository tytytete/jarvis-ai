@echo off
REM Лаунчер Web-UI Джарвиса для Windows.
REM Для ярлыка на рабочем столе: ПКМ по этому файлу -> Отправить -> Рабочий стол.
cd /d "%~dp0jarvis-src"
if not exist ".venv\Scripts\python.exe" (
  echo Первый запуск: установка зависимостей...
  call scripts\bootstrap.bat
)
.venv\Scripts\python.exe main.py --ui
