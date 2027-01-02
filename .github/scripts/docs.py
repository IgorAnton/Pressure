#!/usr/bin/env python3
"""Builds the docs site's pages from README.md, the one place the docs are written.

Each README section (`## ...`) goes to the page PAGES names, one heading level down, and
links between sections are pointed at the page each one landed on. The getting-started
page also shows examples/hello/main.blood as it is, which CI builds and tests. Run from the
repository root: python3 .github/scripts/docs.py [out-dir] (default docs).
"""
import json, os, re, sys

REPO = "https://github.com/IgorAnton/Pressure"

# (file, title, description, README sections in order)
PAGES = [
    ("getting-started", "Getting started", "Install Pressure and run a first app.", ["Install"]),
    ("routing", "Routing and middleware", "Routes, groups, handlers, middleware and the built-ins.", ["API at a glance"]),
    ("effects", "Effects", "How pure handlers ask for I/O: logging, files, typed effects.", ["Effects"]),
    ("html-and-forms", "HTML pages and forms", "Escaped templates, forms, flash messages.", ["HTML pages", "Forms"]),
    ("realtime", "Live updates", "Server-Sent Events, WebSockets and streamed responses.", ["Live updates (Server-Sent Events)", "WebSockets", "Streamed responses"]),
    ("security", "Security", "Defaults, cookies, sessions, passwords, throttling and HTTPS.", ["Security defaults", "Cookies, sessions and passwords", "HTTPS for development"]),
    ("serving", "Serving", "Runtimes, multi-core, processes, static files and limits.", ["Runtime", "Static files"]),
    ("performance", "Performance", "Why it is fast, and the numbers.", ["Why it is fast"]),
    ("testing", "Testing and layout", "The repository, tests and fuzzing.", ["Layout"]),
]
# Sections that stay on the home page after the introduction.
HOME_SECTIONS = ["Not yet"]
SKIP = {"License"}


def slug(title):
    """GitHub's heading anchors, which kramdown's auto ids match for these titles."""
    s = title.strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


def split(readme):
    """(intro, [(title, body)]) where body includes its own `### ` subsections."""
    parts = re.split(r"^## (.+)$", readme, flags=re.M)
    intro, rest = parts[0], parts[1:]
    return intro, [(rest[i].strip(), rest[i + 1]) for i in range(0, len(rest), 2)]


def demote(body):
    # `### x` becomes `#### x`, outside code blocks.
    out, fence = [], False
    for line in body.split("\n"):
        if line.startswith("```"):
            fence = not fence
        if not fence and re.match(r"^#{3,5} ", line):
            line = "#" + line
        out.append(line)
    return "\n".join(out)


def front(title, description, nav_order):
    # Quoted, so a colon in a description can't break the YAML (JSON strings are valid YAML).
    return f"---\ntitle: {json.dumps(title)}\ndescription: {json.dumps(description)}\nnav_order: {nav_order}\n---\n\n"


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "docs"
    readme = open("README.md", encoding="utf-8").read()
    intro, sections = split(readme)
    by_title = dict(sections)
    placed = {}  # anchor -> page file
    for name, _, _, titles in PAGES:
        for t in titles:
            if t not in by_title:
                raise SystemExit(f"README has no section '{t}'")
            placed[slug(t)] = name
            for sub in re.findall(r"^### (.+)$", by_title[t], flags=re.M):
                placed[slug(sub)] = name
    for t, _ in sections:
        if t not in placed.values() and slug(t) not in placed and t not in HOME_SECTIONS and t not in SKIP:
            raise SystemExit(f"README section '{t}' is on no page: add it to PAGES")

    def fix_links(text):
        def anchor(m):
            a = m.group(1)
            if a not in placed:
                raise SystemExit(f"a link points at #{a}, which no page has")
            return f"]({placed[a]}.html#{a})"
        text = re.sub(r"\]\(#([a-z0-9-]+)\)", anchor, text)
        # Links to repository files go to GitHub; links to pages stay.
        def repo_file(m):
            target = m.group(1)
            if re.match(r"^[a-z-]+\.html(#|$)", target):
                return m.group(0)
            return f"]({REPO}/blob/main/{target})"
        text = re.sub(r"\]\((?!https?:|#)([A-Za-z0-9_./#-]+)\)", repo_file, text)
        # Nothing in the README is Liquid, whatever its code holds.
        return "{% raw %}\n" + text + "\n{% endraw %}\n"

    os.makedirs(out, exist_ok=True)
    for order, (name, title, description, titles) in enumerate(PAGES, start=1):
        body = ""
        for t in titles:
            body += f"## {t}\n{demote(by_title[t])}\n"
        if name == "getting-started":
            hello = open("examples/hello/main.blood", encoding="utf-8").read().rstrip()
            body += (
                "## A first app\n\n"
                "This is [`examples/hello`](examples/hello/main.blood), which CI builds and tests on "
                "every change. It serves an HTML page, a JSON route with a path parameter, and "
                "plain text, and keeps a visit count in the app state that every handler borrows.\n\n"
                f"```blood\n{hello}\n```\n\n"
                "Build and run it, then ask it something:\n\n"
                "```sh\nblood build hello.main -o hello\n./hello\n"
                "curl http://127.0.0.1:8080/hello/ada   # {\"message\":\"hello ada\",\"visit\":1}\n```\n\n"
                "The `test` block at the end runs with `blood test`: `pressure.Shard.new(app)` "
                "answers requests in memory through the real routing and response code, without "
                "a socket.\n\n"
                "Next, [routing and middleware](#api-at-a-glance) covers the rest of the API.\n"
            )
        path = os.path.join(out, f"{name}.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(front(title, description, order) + f"# {title}\n\n" + fix_links(body))

    # The home page: the README's introduction, the pages, and what isn't done yet.
    intro_body = re.sub(r"^# Pressure\n+", "", intro)
    intro_body = re.sub(r"^\[!\[ci\].*\n+", "", intro_body, flags=re.M)
    home = intro_body.rstrip() + "\n\n## The guide\n\n"
    for name, title, description, _ in PAGES:
        home += f"- [{title}]({name}.html): {description}\n"
    for t in HOME_SECTIONS:
        home += f"\n## {t}\n{demote(by_title[t])}"
    with open(os.path.join(out, "index.md"), "w", encoding="utf-8") as f:
        f.write(front("Pressure", "A fast, memory-efficient web framework for Blood.", 0) + "# Pressure\n\n" + fix_links(home))
    print(f"wrote {len(PAGES) + 1} pages to {out}/")


if __name__ == "__main__":
    main()
