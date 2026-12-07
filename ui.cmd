@echo off
rem OPM-RT UI 启动器：把 MIDI 拖到这个文件上，或直接双击
cd /d "%~dp0"
python ui_visualizer.py %*
