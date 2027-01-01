"""Use Swift's parser to prove that only one reviewed method body changed."""

from functools import lru_cache
import re
import subprocess

METHODS = {
    "src/apps/ios/Kria/Features/IntakeWake.swift": "wait(timeout:)",
    "src/apps/ios/Kria/Core/PasteboardIntake.swift": "normalizedText(_:)",
}


# Controls compare many edits with the same original. Reuse only successful
# parses of identical bytes and method names within this process.
@lru_cache(maxsize=4)
def split_method(source, method):
    tree = subprocess.run(
        ["swiftc", "-frontend", "-dump-parse", "-"], input=source,
        capture_output=True, timeout=60, check=True,
    ).stdout.decode()
    # Require the immediate body of one type member. Unknown dump formats
    # deliberately leave the change on the full build.
    matches = re.findall(
        r'^    \(func_decl [^\n]* "' + re.escape(method) + r'"[^\n]*\n'
        r'(?:      (?!\(brace_stmt)[^\n]*\n)*'
        r'      \(brace_stmt range=\[<stdin>:(\d+):(\d+) - line:(\d+):(\d+)\]',
        tree, re.MULTILINE,
    )
    (start, col, end, last), = matches
    lines = source.split(b"\n")

    def offset(row, column):
        return sum(len(line) + 1 for line in lines[:int(row)-1]) + int(column) - 1

    left, right = offset(start, col), offset(end, last)
    if source[left:left+1] != b"{" or source[right:right+1] != b"}" or right <= left:
        raise ValueError("unrecognized Swift source range")
    return source[:left+1], source[left+1:right], source[right:]


def body_only(path, before, after):
    if path not in METHODS or before == after:
        return False
    try:
        prefix, old, suffix = split_method(before, METHODS[path])
        new_prefix, new, new_suffix = split_method(after, METHODS[path])
    except (ValueError, OSError, subprocess.SubprocessError):
        return False
    # Neither reviewed body needs strings, directives, macros or comments.
    return (prefix, suffix) == (new_prefix, new_suffix) and not re.search(
        rb'["#/]|\blocalized\b', old + new
    )
