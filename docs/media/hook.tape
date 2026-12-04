# Render from the repo root after `uv sync`: brew install vhs && vhs docs/media/hook.tape
# The hidden setup points HOME at /tmp so `treering init` never touches real agent settings.
Output docs/media/hook.gif
Set Shell bash
Set FontSize 15
Set Width 1100
Set Height 680
Set Theme "Catppuccin Mocha"
Set TypingSpeed 40ms

Hide
Type "unset CLAUDE_CONFIG_DIR XDG_CONFIG_HOME TREERING_LOG; export HOME=/tmp/treering-demo PATH=$PWD/.venv/bin:$PATH; rm -rf $HOME; mkdir -p $HOME/.claude $HOME/.config/opencode; clear"
Enter
Show

Type "treering init"
Enter
Sleep 4s
Type "clear"
Enter
Type "treering demo --hook --pace 1"
Enter
Sleep 12s
