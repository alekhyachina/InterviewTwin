@echo off
rem Interview Twin assistant: Claude, through your own Anthropic API key. Works in PowerShell and in cmd.
rem   .\ask.cmd                        a conversation
rem   .\ask.cmd "your question"        one question, then stop
rem   .\ask.cmd --effort medium        cheaper, for simple questions
set "PY=%USERPROFILE%\.venvs\interview-twin\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0assistant\assistant.py" %*
