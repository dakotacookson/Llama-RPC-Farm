"""The pseudonymous id that keys each person's data (memory, skills, prompts...).

It is derived from the person's farm access key: sha256("<scope>:<key>"),
first 16 hex digits. Access keys are long random strings, so a fast hash is the
right tool: nothing can be guessed back from the id, and a slow password hash
would add nothing. Changing this function would orphan every person's stored
data, so all callers share this one definition.
"""

import hashlib


def owner_id(key: str, scope: str = "assistant") -> str:
    return hashlib.sha256((scope + ":" + (key or "")).encode("utf-8")).hexdigest()[:16]
