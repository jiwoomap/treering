# Render from the repo root after `uv sync`: vhs docs/media/ui.tape
# The hidden setup feeds sample calls into a throwaway log under /tmp while the dashboard runs.
Output docs/media/ui.gif
Set Shell bash
Set FontSize 14
Set Width 1300
Set Height 470
Set Theme "Catppuccin Mocha"
Set TypingSpeed 40ms

Hide
Type "export PATH=$PWD/.venv/bin:$PATH TREERING_LOG=/tmp/treering-ui-demo/rings.jsonl; rm -rf /tmp/treering-ui-demo; (sleep 2.5; python docs/media/ui_feed.py $TREERING_LOG 0.7) >/dev/null 2>&1 & clear"
Enter
Show

Type "treering ui"
Enter
Sleep 14s
Screenshot docs/media/ui.png
Type "q"
