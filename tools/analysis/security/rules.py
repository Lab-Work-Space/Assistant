"""Secret patterns as data (spec r2 7.2). Pure `re`: loaded by path from the host tool and from the sandbox child (no package import).
The first group is a copy of core/functions/logs/masking._REGEXES (line-based, so the private key is its header only); then the extras.
A finding is the rule NAME only, never the matched text (R-S3)."""
import re

PATTERNS = (
    ("discord_token", r"[MN][A-Za-z\d_-]{23,25}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,}"),
    ("anthropic_key", r"sk-ant-[A-Za-z0-9_-]{10,}"),
    ("google_api_key", r"AIza[0-9A-Za-z_-]{35}"),
    ("discord_webhook", r"discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]+"),
    ("db_url_password", r"postgres(?:ql)?(?:\+\w+)?://[^:/\s]+:[^@\s]+@"),
    ("bearer_token", r"(?i)\bBearer\s+[^\s*][^\s]*"),
    ("auth_header", r"(?i)^\s*(?:x-api-key|x-goog-api-key|authorization)\s*[:=]\s*\S"),
    ("google_oauth", r"ya29\.[\w-]+"),
    ("webhook_path", r"/webhooks/\d+/[\w-]{60,}"),
    ("github_token", r"gh[pousr]_[A-Za-z0-9]{36,}"),
    ("github_pat", r"github_pat_[A-Za-z0-9_]{22,}"),
    ("clickup_token", r"pk_[0-9]+_[A-Z0-9]{20,}"),
    ("google_client_secret", r"GOCSPX-[A-Za-z0-9_-]{20,}"),
    ("google_refresh", r"1//[0-9A-Za-z_-]{30,}"),
    ("private_key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # extras
    ("aws_access_key", r"AKIA[0-9A-Z]{16}"),
    ("slack_token", r"xox[abpr]-"),
    ("generic_secret", r"(?i)(?:password|secret|token|api_key)\s*[:=]\s*['\"][^'\"]{8,}"),
)
COMPILED = tuple((n, re.compile(p)) for n, p in PATTERNS)


def hits(line: str) -> list[str]:
    """Rule names matching `line` (names only)."""
    return [n for n, r in COMPILED if r.search(line)]
