# Настройка среды разработки (SETUP)

## 1. Требования на ПК (Windows 11)
- **Python 3.14:** `T:\Tools and programs\Python\Python314\python.exe` (установлен)
- **Node.js & npm:** установлен
- **Git:** установлен
- **Ollama:** установлена (для локальных моделей на RTX 4060 8 GB)
- **Rust (`rustup` + `cargo`):** потребуется на Фазе 5 для сборки нативного приложения **Tauri v2** (`winget install Rustlang.Rustup`).

## 2. Настройка Python-окружения
```powershell
cd C:\Users\I_Saver1x_I\SPECIAL_PROJECTS\Factorio_AI_Assistant
& "T:\Tools and programs\Python\Python314\python.exe" -m venv .venv
.\.venv\Scripts\Activate.ps1
```

## 3. Настройка Git и GitHub (для быстрых коммитов)
Если ещё не заданы имя и email в Git:
```powershell
git config user.name "I_Saver1x_I"
git config user.email "твой_email@example.com"
```
После создания пустого репозитория на GitHub:
```powershell
git remote add origin https://github.com/<USERNAME>/Factorio_AI_Assistant.git
git push -u origin main
```

## 4. Как работать с Claude Code в этом проекте
1. Открывай терминал / Claude Code прямо в `C:\Users\I_Saver1x_I\SPECIAL_PROJECTS\Factorio_AI_Assistant`.
2. Claude Code автоматически прочитает `CLAUDE.md` при старте сессии.
3. По правилам `CLAUDE.md` он будет сам обновлять `docs/PROGRESS.md`, `docs/CHANGELOG.md` и `docs/ARCHITECTURE.md` после каждой задачи и делать атомарные коммиты.
