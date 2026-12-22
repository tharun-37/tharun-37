#!/usr/bin/env python3
"""Generate the profile README directly from live GitHub statistics."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from html import escape
from pathlib import Path

API_URL = "https://api.github.com"
GRAPHQL_URL = f"{API_URL}/graphql"
LOGIN = os.environ.get("PROFILE_USER", "tharun-37")
README = Path(__file__).resolve().parent.parent / "README.md"


def get_token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("METRICS_TOKEN")
    if token:
        return token.strip()
    try:
        return subprocess.check_output(
            ["gh", "auth", "token"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise SystemExit(
            "GITHUB_TOKEN is not set and `gh auth token` could not provide one."
        ) from error


def github_request(
    url: str, token: str, *, data: dict | None = None, accept: str = "application/vnd.github+json"
) -> dict:
    headers = {
        "Accept": accept,
        "Authorization": f"Bearer {token}",
        "User-Agent": f"{LOGIN}-profile-metrics",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


PROFILE_QUERY = """
query ProfileMetrics($login: String!) {
  user(login: $login) {
    name
    login
    createdAt
    followers { totalCount }
    following { totalCount }
    organizations(first: 1) { totalCount }
    starredRepositories(first: 1) { totalCount }
    watching(first: 1) { totalCount }
    sponsorshipsAsSponsor(first: 1) { totalCount }
    sponsorshipsAsMaintainer(first: 1) { totalCount }
    issueComments(first: 1) { totalCount }
    packages(first: 1) { totalCount }
    repositoriesContributedTo(
      first: 1
      includeUserRepositories: true
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
    ) { totalCount }
    contributedLanguages: repositoriesContributedTo(
      first: 100
      includeUserRepositories: false
      contributionTypes: [COMMIT]
    ) {
      nodes {
        languages(first: 8) {
          edges { node { name } }
        }
      }
    }
    repositories(
      ownerAffiliations: OWNER
      first: 100
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      totalCount
      totalDiskUsage
      nodes {
        name
        isFork
        stargazerCount
        forkCount
        watchers { totalCount }
        diskUsage
        releases { totalCount }
        licenseInfo { name spdxId }
        primaryLanguage { name }
        languages(first: 100, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node { name }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalIssueContributions
      totalPullRequestContributions
      totalPullRequestReviewContributions
      restrictedContributionsCount
      contributionCalendar { totalContributions }
    }
  }
}
"""


def fetch_profile(token: str) -> dict:
    payload = github_request(
        GRAPHQL_URL, token, data={"query": PROFILE_QUERY, "variables": {"login": LOGIN}}
    )
    if payload.get("errors"):
        messages = "; ".join(error.get("message", "unknown error") for error in payload["errors"])
        raise SystemExit(f"GitHub GraphQL error: {messages}")
    user = payload.get("data", {}).get("user")
    if not user:
        raise SystemExit(f"GitHub user not found: {LOGIN}")
    return user


def fetch_all_time_commits(token: str, user: dict) -> int:
    query = urllib.parse.urlencode({"q": f"author:{LOGIN}", "per_page": 1})
    try:
        result = github_request(
            f"{API_URL}/search/commits?{query}", token, accept="application/vnd.github+json"
        )
        total = int(result.get("total_count", 0))
        if total > 0:
            return total
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError) as error:
        print(f"Warning: commit search failed ({error}); using contribution total.", file=sys.stderr)

    contributions = user.get("contributionsCollection", {})
    return int(contributions.get("totalCommitContributions") or 0) + int(
        contributions.get("restrictedContributionsCount") or 0
    )


def fetch_package_count(token: str, user: dict) -> int:
    count = int(user.get("packages", {}).get("totalCount") or 0)
    try:
        packages = github_request(
            f"{API_URL}/users/{urllib.parse.quote(LOGIN)}/packages?package_type=container&per_page=100",
            token,
        )
        if isinstance(packages, list):
            count += len(packages)
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError):
        pass
    return count


def format_bytes(value: float) -> str:
    units = ["B", "kB", "MB", "GB", "TB"]
    amount = float(value)
    index = 0
    while amount >= 1000 and index < len(units) - 1:
        amount /= 1000
        index += 1

    if amount >= 100:
        formatted = f"{amount:.0f}"
    elif amount >= 10:
        formatted = f"{amount:.1f}"
    elif index == 0:
        formatted = f"{amount:.0f}"
    else:
        formatted = f"{amount:.2f}"
    return f"{formatted} {units[index]}"


def plural(count: int, singular: str, plural_form: str | None = None) -> str:
    return singular if count == 1 else (plural_form or f"{singular}s")


def joined_ago(created_at: str, now: datetime) -> str:
    created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    years = now.year - created.year - ((now.month, now.day) < (created.month, created.day))
    if years >= 1:
        return f"{years} {plural(years, 'year')} ago"

    months = (now.year - created.year) * 12 + now.month - created.month
    if now.day < created.day:
        months -= 1
    if months >= 1:
        return f"{months} {plural(months, 'month')} ago"

    days = (now - created).days
    return f"{max(days, 0)} {plural(max(days, 0), 'day')} ago"


def display_name(user: dict) -> str:
    return (user.get("name") or "").strip() or user.get("login", LOGIN)


def build_readme(user: dict, all_time_commits: int, package_count: int, now: datetime) -> str:
    repositories = user.get("repositories", {})
    nodes = repositories.get("nodes") or []
    owned_nodes = [repo for repo in nodes if not repo.get("isFork")]

    languages: dict[str, int] = defaultdict(int)
    licenses: Counter[str] = Counter()
    releases = 0
    stargazers = 0
    forkers = 0
    watchers = 0
    for repo in owned_nodes:
        releases += int((repo.get("releases") or {}).get("totalCount") or 0)
        stargazers += int(repo.get("stargazerCount") or 0)
        forkers += int(repo.get("forkCount") or 0)
        watchers += int((repo.get("watchers") or {}).get("totalCount") or 0)
        license_info = repo.get("licenseInfo") or {}
        if license_info.get("name"):
            licenses[license_info["name"]] += 1
        for edge in (repo.get("languages") or {}).get("edges") or []:
            name = (edge.get("node") or {}).get("name")
            if name:
                languages[name] += int(edge.get("size") or 0)

    contributed_languages = set()
    for repo in (user.get("contributedLanguages") or {}).get("nodes") or []:
        for edge in (repo.get("languages") or {}).get("edges") or []:
            name = (edge.get("node") or {}).get("name")
            if name:
                contributed_languages.add(name)

    unique_languages = set(languages) | contributed_languages
    ranked_languages = sorted(languages.items(), key=lambda item: (-item[1], item[0]))
    top_languages = ranked_languages[:8]
    visible_language_bytes = sum(size for _, size in top_languages)
    preferred_license = licenses.most_common(1)[0][0] if licenses else "None"

    contributions = user.get("contributionsCollection", {})
    activity_commits = all_time_commits
    reviews = int(contributions.get("totalPullRequestReviewContributions") or 0)
    pull_requests = int(contributions.get("totalPullRequestContributions") or 0)
    issues = int(contributions.get("totalIssueContributions") or 0)
    issue_comments = int((user.get("issueComments") or {}).get("totalCount") or 0)

    organizations = int((user.get("organizations") or {}).get("totalCount") or 0)
    following = int((user.get("following") or {}).get("totalCount") or 0)
    sponsoring = int((user.get("sponsorshipsAsSponsor") or {}).get("totalCount") or 0)
    starred = int((user.get("starredRepositories") or {}).get("totalCount") or 0)
    watching = int((user.get("watching") or {}).get("totalCount") or 0)
    sponsors = int((user.get("sponsorshipsAsMaintainer") or {}).get("totalCount") or 0)
    followers = int((user.get("followers") or {}).get("totalCount") or 0)
    contributed_to = int((user.get("repositoriesContributedTo") or {}).get("totalCount") or 0)
    repo_count = int(repositories.get("totalCount") or 0)
    disk_usage = format_bytes(int(repositories.get("totalDiskUsage") or 0) * 1000)

    updated = f"{now.day} {now:%b %Y, %H:%M:%S} UTC"

    name = escape(display_name(user))
    login = escape(user.get("login", LOGIN))
    joined = joined_ago(user.get("createdAt", ""), now)
    license_text = escape(preferred_license)
    license_label = license_text if license_text.endswith("License") else f"{license_text} license"

    language_colors = {
        "Python": "🟦",
        "TypeScript": "🟦",
        "JavaScript": "🟨",
        "HTML": "🟧",
        "Java": "🟫",
        "CSS": "🟪",
        "Kotlin": "🟪",
        "Shell": "🟩",
        "Vue": "🟩",
        "SCSS": "🟪",
        "Rust": "🟧",
        "Go": "🟦",
        "C": "🟦",
        "C++": "🟦",
        "C#": "🟩",
        "Ruby": "🟥",
        "PHP": "🟪",
        "Swift": "🟧",
        "Dart": "🟦",
        "R": "🟦",
        "Lua": "🟦",
    }

    bar_cells = 20
    language_rows = []
    for language, size in top_languages:
        share = (size / visible_language_bytes * 100) if visible_language_bytes else 0
        marker = language_colors.get(language, "🟦")
        filled = max(1, int(share * bar_cells / 100 + 0.5)) if share > 0 else 0
        filled = min(filled, bar_cells)
        bar = f"{marker * filled}{'⬜' * (bar_cells - filled)}"
        language_rows.append(
            f"<tr><td><b>{escape(language)}</b></td>"
            f"<td>{bar}</td>"
            f"<td align=\"right\"><b>{share:.2f}%</b><br><sub>{format_bytes(size)}</sub></td></tr>"
        )

    activity_rows = [
        f"⚡ <b>{activity_commits}</b> Commits",
        f"👀 <b>{reviews}</b> Pull requests reviewed",
        f"🔀 <b>{pull_requests}</b> Pull requests opened",
        f"❗ <b>{issues}</b> Issues opened",
        f"💬 <b>{issue_comments}</b> Issue comments",
    ]
    community_rows = [
        f"🏢 Member of <b>{organizations}</b> {plural(organizations, 'organization')}",
        f"➕ Following <b>{following}</b> {plural(following, 'user')}",
        f"💖 Sponsoring <b>{sponsoring}</b> {plural(sponsoring, 'repository', 'repositories')}",
        f"⭐ Starred <b>{starred}</b> {plural(starred, 'repository', 'repositories')}",
        f"👁️ Watching <b>{watching}</b> {plural(watching, 'repository', 'repositories')}",
    ]
    repository_rows = [
        f"📄 Prefers <b>{license_label}</b>",
        f"🏷️ <b>{releases}</b> {plural(releases, 'Release')}",
        f"📦 <b>{package_count}</b> {plural(package_count, 'Package')}",
        f"💾 <b>{disk_usage}</b> used",
        f"💖 <b>{sponsors}</b> {plural(sponsors, 'Sponsor')}",
        f"🌟 <b>{stargazers}</b> {plural(stargazers, 'Stargazer')}",
        f"🍴 <b>{forkers}</b> {plural(forkers, 'Forker')}",
        f"👁️ <b>{watchers}</b> {plural(watchers, 'Watcher')}",
        f"🌐 <b>{len(unique_languages)}</b> {plural(len(unique_languages), 'Language')}",
    ]

    lines = [
        "<p align=\"center\">",
        f"  <img src=\"https://github.com/{login}.png?size=200\" width=\"96\" height=\"96\" alt=\"{name}\">",
        "</p>",
        "",
        f"<h1 align=\"center\">{name}</h1>",
        "",
        "<p align=\"center\">",
        f"  <code>@{login}</code> · Joined GitHub {joined}<br>",
        f"  Followed by <b>{followers}</b> {plural(followers, 'user')} · Contributed to <b>{contributed_to}</b> {plural(contributed_to, 'repository', 'repositories')}",
        "</p>",
        "",
        "<table>",
        "<tr>",
        "<td valign=\"top\" width=\"50%\">",
        "",
        "<h3>📈 Activity</h3>",
        "",
        "<br>".join(activity_rows),
        "",
        "</td>",
        "<td valign=\"top\" width=\"50%\">",
        "",
        "<h3>👥 Community stats</h3>",
        "",
        "<br>".join(community_rows),
        "",
        "</td>",
        "</tr>",
        "</table>",
        "",
        "<h3>📦 " + f"{repo_count} " + plural(repo_count, "Repository", "Repositories") + "</h3>",
        "",
        "<table>",
        "<tr>",
        f"<td>{repository_rows[0]}</td>",
        f"<td>{repository_rows[1]}</td>",
        f"<td>{repository_rows[2]}</td>",
        "</tr>",
        "<tr>",
        f"<td>{repository_rows[3]}</td>",
        f"<td>{repository_rows[4]}</td>",
        f"<td>{repository_rows[5]}</td>",
        "</tr>",
        "<tr>",
        f"<td>{repository_rows[6]}</td>",
        f"<td>{repository_rows[7]}</td>",
        f"<td>{repository_rows[8]}</td>",
        "</tr>",
        "</table>",
        "",
        f"<h3>🧠 Most used languages</h3>",
        "",
        "<table>",
        *language_rows,
        "</table>",
        "",
        "<p align=\"right\">",
        "  <sub><i>These metrics include private contributions.</i><br>",
        f"  <i>Last updated {updated} · <a href=\"https://github.com/{login}/{login}/actions/workflows/metrics.yml\">generated automatically</a></i></sub>",
        "</p>",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    token = get_token()
    user = fetch_profile(token)
    now = datetime.now(timezone.utc)
    all_time_commits = fetch_all_time_commits(token, user)
    package_count = fetch_package_count(token, user)
    content = build_readme(user, all_time_commits, package_count, now)

    current = README.read_text(encoding="utf-8") if README.exists() else ""
    if current != content:
        README.write_text(content, encoding="utf-8", newline="\n")
        print(f"Updated {README}")
    else:
        print(f"{README} is already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
