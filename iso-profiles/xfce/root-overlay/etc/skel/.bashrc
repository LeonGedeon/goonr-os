#
# ~/.bashrc
#

# If not running interactively, don't do anything
[[ $- != *i* ]] && return

# alias ls='ls --color=auto'
# alias grep='grep --color=auto'
# PS1='[\u@\h \W]\$ '

# GoonR OS: show the system banner on interactive terminals (a new XFCE
# terminal, a getty login, ssh). Non-interactive shells returned above, and
# the extra guards keep it out of `bash -i` runs whose stdout is a pipe/file
# and out of systems where fastfetch is not installed.
if [[ -t 1 ]] && command -v fastfetch >/dev/null 2>&1; then
    fastfetch
fi
