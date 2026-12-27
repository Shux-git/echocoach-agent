@echo off
chcp 65001 >nul
title EchoCoach 本地 Linux 服务（不要关闭此窗口）
echo 正在启动 WSL Ubuntu 中的 EchoCoach 服务...
wsl -d EchoCoach-Ubuntu -u root -e bash -lc "systemctl start echocoach nginx && systemctl is-active echocoach nginx && echo 已启动: http://localhost （保持此窗口打开；关闭窗口后服务会停止） && sleep infinity"