#!/bin/bash
# Optional preflight check for commands. Stops what could show or lose a .env file; .env.example is allowed.
# Gets the call as JSON on standard input. Exit code 2 blocks the call and reports the reason.
#
# It is a net against mistakes, not a wall: somebody who wants to get around it will. Two ideas keep it simple:
#   - A command may name the file only where that can't show it: is it there, a list of names, --env-file, a text.
#   - The same passwords are in the containers, so the usual ways to print a container's settings are stopped too.
IFS= read -r -d '' call
case ${call,,} in *.env*|*docker*|*environ*|*grep*|*rg\ *|*recurse*) ;; *) exit 0 ;; esac

printf '%s' "$call" | awk '
function stop() { exit 42 }

# The text of a JSON string, in small letters: Windows and PowerShell don'\''t tell them apart either.
function plain(s,   i, c, out) {
    while (i = index(s, "\\")) {
        c = substr(s, i + 1, 1)
        out = out substr(s, 1, i - 1) (c == "n" ? "\n" : c == "t" || c == "r" ? " " : c == "u" ? letter(substr(s, i + 2, 4)) : c)
        s = substr(s, i + (c == "u" ? 6 : 2))
    }
    return tolower(out s)
}
function letter(code) { return code == "003c" ? "<" : code == "003e" ? ">" : code == "0026" ? "&" : code == "0027" ? "\047" : "?" }

function names_it(s) { return s ~ /(^|[^a-z0-9_])\.env([^a-z]|$)/ }

# Takes out what somebody only writes down: the text between <<\047E\047 and E. Commands for a shell stay in. In a program
# for Python or another language, a quoted file name counts, because that is how it would be opened.
function without_notes(s,   line, word, rest, end, note) {
    while (match(s, /[^\n]*<<-?[ ]*["\047][a-z_]+["\047][^\n]*\n/)) {
        line = substr(s, RSTART, RLENGTH); rest = substr(s, RSTART + RLENGTH)
        word = line; sub(/.*<<-?[ ]*["\047]/, "", word); sub(/[^a-z_].*/, "", word)
        end = index("\n" rest "\n", "\n" word "\n")
        if (!end || line ~ /(^|[ ;&|(\/])(ba|z|pw)?sh |powershell/) return s
        note = substr(rest, 1, end)
        if (line !~ /(^|[ ;&|(])(cat|tee) / && note ~ /["\047\/]\.env(\.[a-z]+)?\*?["\047]/) stop()
        sub(/<<-?/, "", line)
        s = substr(s, 1, RSTART - 1) line substr(rest, end)
    }
    return s
}

# Cuts a line of commands into single commands. A separator between quotes is text, but $( starts a command there too.
function check_all(s,   i, c, two, quote, depth, part, before) {
    for (i = 1; i <= length(s); i++) {
        c = substr(s, i, 1); two = substr(s, i, 2)
        if (quote == "\"" && c == "\\") { part = part two; i++ }
        else if (quote != "\047" && two == "$(") { check(part); part = ""; before[++depth] = quote; quote = ""; i++ }
        else if (quote != "\047" && c == "`") { check(part); part = "" }
        else if (quote != "") { part = part c; if (c == quote) quote = "" }
        else if (c == "\"" || c == "\047") { part = part c; quote = c }
        else if (c == "(") { check(part); part = ""; before[++depth] = "" }
        else if (c == ")") { check(part); part = ""; if (depth) quote = before[depth--] }
        else if (c == "#" && (part == "" || part ~ /[ \t]$/)) { while (i < length(s) && substr(s, i + 1, 1) != "\n") i++ }
        else if (c ~ /[;&|\n]/ || two == "{ ") { check(part); part = "" }
        else part = part c
    }
    check(part)
}

function check(s,   first) {
    sub(/^[ \t]+/, "", s)
    while (sub(/^(if|then|do|else|elif|while|until|!|-not|time|exec|sudo)[ \t]+/, "", s)) ;
    first = s; sub(/[ \t].*/, "", first)

    if (names_it(s)) {
        if (s ~ /[<>][ ]*["\047]?[^ ]*\.env/) stop()
        if (first ~ /^(ls|dir|find|get-childitem|gci)$/) {
            # The list of names goes to another command
            if (all ~ /xargs|-exec|-delete|get-content|select-string|foreach|remove-item|copy-item|while +read|(\$\(|`) *(ls|dir|find) /) stop()
        } else if (first ~ /^[ef]?grep$/ && places(s) < 2 && s !~ / (-[a-z]*[ef]|--regexp|--file)/) {
            # Only a word to look for and no file: it filters what another command prints
        } else if (s ~ /^(git +(commit|tag)|gh +(pr|issue)) /) {
            # In the text for people, but not as a file to take the text from
            text = s; gsub(/ (-[a-z]*m|-b|--message|--body|--title)[= ]+@?("([^"\\]|\\.)*"|\047[^\047]*\047)/, " ", text)
            if (names_it(text)) stop()
        } else if (first !~ /^(echo|printf|write-host|write-output|test|\[|\[\[|stat|test-path)$/ &&
                   s !~ /^git +(check-ignore|status|ls-files) /) stop()
    }
    if (s ~ /^docker(-compose| +compose)( .*)? config( |$)/ &&
        s !~ / (-q|--quiet|--services|--images|--volumes|--networks|--profiles|--no-interpolate)( |$)/) stop()
    if ((s ~ /^docker(-compose| +compose)( .*)? (exec|run) / || s ~ /^docker( +container)? +exec / || with_passwords && s ~ /^docker +run /) &&
        s !~ /^docker(-compose| +compose)( +--?[a-z-]+([= ]+(dev|jobs))?)* +(exec|run)( +-[-a-z]*)* +(dev|dag-tests) /) {   # these two have no passwords
        in_container = 1
        if (s ~ /[ "\047\/=]printenv|--entrypoint[= ]env|[ "\047\/]env([ "\047]*$|[ ]*[|;&>"\047])/) stop()
    }
    if (s ~ /^docker( +container)? +inspect( |$)/ && s !~ /--type[= ](image|network|volume)/ &&
        (s !~ / (-f|--format)[= ]/ || s ~ /env|json +\.(config)? *}|{{ *\.(config)? *}/)) stop()
    if (first ~ /^[ef]?grep$/ && s ~ / (-[a-z]*r[a-z]*|--recursive)( |$)/ && !excluded && s !~ /--include/ &&
        (places(s) < 2 || last ~ /^(\.\.?\/?|(\.\/)?\*|\$pwd\/?)$/)) stop()   # in the project folder itself, it finds .env
    if (first == "rg" && !excluded && s ~ / -[a-z]*uu|--hidden.*--no-ignore|--no-ignore.*--hidden/) stop()
}

# Does a program take all settings at once, instead of one by its name? In Python, awk, Perl or a shell.
function all_settings(s) {
    gsub(/for +\(?[a-z_, ()]+ +in +(os\.)?environ/, "(environ)", s)   # not the same as: if "NAME" in os.environ
    return s ~ /(\(|,|\*\*) *(os\.)?environ *([^a-z0-9_.\[ ]|$)|environ\.(items|values|copy)|%env([^a-z_]|$)/ ||
           s ~ /(export +-p|declare +-[a-z]*[xp]) *([^-a-z_ ]|$)/
}

# How many things a grep names besides its options: the word to look for, and then the files. The last one is kept.
function places(s,   words, n, i, count) {
    gsub(/"[^"]*"|\047[^\047]*\047/, "text", s)
    n = split(s, words, /[ \t]+/)
    for (i = 2; i <= n; i++) if (words[i] != "" && words[i] !~ /^(-|[0-9]*>)/) { count++; last = words[i] }
    return count
}

{ call = call $0 "\n" }
END {
    while (match(call, /"([^"\\]|\\.)*"/)) {
        text = substr(call, RSTART + 1, RLENGTH - 2); call = substr(call, RSTART + RLENGTH)
        if (call ~ /^[ \n]*:[ \n]*"/) key = text
        else { if (!(key in value)) value[key] = text; key = "" }
    }
    split("file_path path glob notebook_path", files, " ")
    for (i in files) {
        s = plain(value[files[i]]); gsub(/\.env\.example/, "", s)
        if (s !~ /^!/ && names_it(s)) stop()
    }
    all = value["command"]
    while (match(all, / -[a-dg-zA-DG-Z]?[a-dg-zA-DG-Z]?[EF][a-dg-zA-DG-Z]?[a-dg-zA-DG-Z]? /))   # grep -E is not grep -e: it takes no word after it
        all = substr(all, 1, RSTART) "-" substr(all, RSTART + RLENGTH - 1)
    everything = plain(all)
    all = without_notes(everything)
    gsub(/\.env\.example/, "", all)
    with_passwords = gsub(/--env-file[= ]+["\047]?[^ "\047;|&]*/, "", all)
    excluded = gsub(/(--exclude[= ]|(-not|!) +-i?name +|-exclude +|-g *|--glob[= ])["\047]?!?[^ "\047]*\.env[^ "\047]*["\047]?/, " ", all)
    if (all ~ /\/proc\/[^ ]*\/environ/) stop()
    if (all ~ /(^|[ ;|(])(get-childitem|gci|dir|ls)( +(-path +)?["\047]?\.?[\/\\]?["\047]?)? +-r(ecurse)?( |$)/ &&
        all ~ /select-string|get-content/ && all !~ / -(filter|include|exclude) /) stop()
    check_all(all)
    if (in_container && all_settings(everything)) stop()   # also when the program stands in a note, below the command
}'
if [ $? = 42 ]; then
    echo "Blocked: this could show or lose the passwords in .env, or print them from a container. Keep credentials private." \
        "Need one value? Ask the owner. Need something else? docker compose config --quiet, docker inspect --format '{{.State.Status}}'," \
        "grep -r with --exclude='.env*', or the tools Read, Grep and Edit for other files." >&2
    exit 2
fi
exit 0
