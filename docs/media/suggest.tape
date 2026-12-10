# Render from the repo root after `uv sync`: vhs docs/media/suggest.tape
# The hidden setup builds a throwaway project and log under /tmp with docs/media/suggest_feed.py.
Output docs/media/suggest.gif
Set Shell bash
Set FontSize 14
Set Width 1340
Set Height 440
Set Theme "Catppuccin Mocha"
Set TypingSpeed 35ms

Hide
Type "export PATH=$PWD/.venv/bin:$PATH TREERING_LOG=/tmp/treering-suggest-demo/rings.jsonl PS1='$ '; python docs/media/suggest_feed.py /tmp/treering-suggest-demo && cd /tmp/treering-suggest-demo/app && clear"
Enter
Sleep 3s
Show

Type "treering suggest"
Enter
Sleep 5.5s
Screenshot docs/media/suggest.png
Type "clear"
Enter
Type "treering suggest --show fix"
Enter
Sleep 5s
Type "clear"
Enter
Type "treering suggest --show fix | git apply && tail -8 .claude/skills/release/SKILL.md"
Enter
Sleep 4.5s
Type "clear"
Enter
Type "treering suggest --limit 1"
Enter
Sleep 4s
