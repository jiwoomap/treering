# Render from the repo root after `uv sync`: vhs docs/media/ui.tape
# The hidden setup feeds sample sessions into a throwaway log under /tmp while the dashboard runs.
Output docs/media/ui.gif
Set Shell bash
Set FontSize 14
Set Width 1340
Set Height 520
Set Theme "Catppuccin Mocha"
Set TypingSpeed 40ms

Hide
Type "export PATH=$PWD/.venv/bin:$PATH TREERING_LOG=/tmp/treering-ui-demo/rings.jsonl; rm -rf /tmp/treering-ui-demo; (sleep 1.2; python docs/media/ui_feed.py $TREERING_LOG 0.3) >/dev/null 2>&1 & clear"
Enter
Show

Type "treering ui"
Enter
Sleep 7.5s
Type "jjjjjjj"
Sleep 1.2s
Screenshot docs/media/ui.png
Sleep 1.0s
Type "5"
Sleep 0.6s
Type "jjjjjj"
Sleep 1.2s
Screenshot docs/media/insights.png
Sleep 1.4s
Type "2"
Sleep 1.6s
Type "3"
Sleep 1.4s
Type "1"
Sleep 1.0s
Type "q"
