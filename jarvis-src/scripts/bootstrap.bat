@echo off
REM Первый запуск Джарвиса на Windows: venv + зависимости, затем запуск UI.
setlocal
cd /d "%~dp0.."

if not exist "..\config\.env" if exist "..\config\.env.example" (
  copy "..\config\.env.example" "..\config\.env" >nul
  echo Создан config\.env из примера — API-ключ впиши в приложении ^(Настройки^).
)

where python >nul 2>nul
if errorlevel 1 (
  echo ОШИБКА: не найден Python. Установи Python 3.10+ с https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Создаю виртуальное окружение .venv ...
  python -m venv .venv || (echo ОШИБКА: не удалось создать venv. & pause & exit /b 1)
)

echo Устанавливаю зависимости ...
.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt || (
  echo ОШИБКА: pip install завершился с ошибкой ^(нужен интернет^).
  pause
  exit /b 1
)

if not exist ".cache\vosk-model-small-ru-0.22" (
  echo Скачиваю модель распознавания речи Vosk (~45 МБ) ...
  mkdir .cache 2>nul
  curl -L --fail -o "%TEMP%\vsm.zip" https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip && (
    tar -xf "%TEMP%\vsm.zip" -C .cache
    del "%TEMP%\vsm.zip"
  ) || echo Не удалось скачать модель Vosk — голосовой ввод пока недоступен.
)

echo.
echo === Установка завершена, запускаю Джарвис ===
start "" .venv\Scripts\pythonw.exe main.py --ui
exit /b 0
