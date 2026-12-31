# Records docs/demo.gif from the real demo against the running stack: make record
# https://github.com/charmbracelet/vhs

Output docs/demo.gif

Require uv
Set Shell "bash"
Set FontSize 15
Set Width 1440
Set Height 640
Set Padding 24
Set Theme "Catppuccin Mocha"
Set TypingSpeed 60ms
Env DEMO_PAUSE "2.8"
Env PS1 "$ "

Hide
Type "clear"
Enter
Show

Sleep 600ms
Type "make demo"
Sleep 400ms
Enter
Sleep 22s
Sleep 5s
