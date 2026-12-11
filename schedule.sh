#!/bin/zsh
# Работа на этом Mac (нужна, только если что-то не запускается на хостинге).
#   ./schedule.sh robot on 9   сбор дел каждый день в 9:00     ./schedule.sh robot off
#   ./schedule.sh bot on       постоянно работающий бот        ./schedule.sh bot off
set -e
usage() { sed -n '2,4p' "$0"; exit 2 }
[[ "$1" == (robot|bot) && "$2" == (on|off) ]] || usage
DIR="${0:A:h}"; ID="local.wb-courts-$1"; PLIST="$HOME/Library/LaunchAgents/$ID.plist"; LOG="$HOME/Library/Logs/wb-courts-$1.log"
launchctl bootout "gui/$UID/$ID" 2>/dev/null || true
rm -f "$PLIST"
[[ "$2" == off ]] && { echo "Выключено: $1"; exit 0 }
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$DIR/data"
plutil -create xml1 "$PLIST"
add() { plutil -insert "$1" "$2" "$3" "$PLIST" }
add Label -string "$ID"
plutil -insert ProgramArguments -json '[]' "$PLIST"
add ProgramArguments.0 -string "$DIR/.venv/bin/python"
if [[ "$1" == robot ]]; then
  HOUR="${3:-9}"; [[ "$HOUR" == <0-23> ]] || { rm -f "$PLIST"; echo "Час должен быть от 0 до 23"; exit 2 }
  add ProgramArguments.1 -string "$DIR/robot.py"; add ProgramArguments.2 -string run
  plutil -insert StartCalendarInterval -json "{\"Hour\":$HOUR,\"Minute\":0}" "$PLIST"
else
  add ProgramArguments.1 -string "$DIR/bot.py"; add ProgramArguments.2 -string serve
  add RunAtLoad -bool true; add KeepAlive -bool true; add ThrottleInterval -integer 60
fi
add StandardOutPath -string "$LOG"; add StandardErrorPath -string "$LOG"
plutil -lint -s "$PLIST"
launchctl bootstrap "gui/$UID" "$PLIST"
echo "Включено: $1. Журнал: $LOG"
