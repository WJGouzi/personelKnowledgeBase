"""Conservative, local-only answers for credential lookups."""

import re

PASSWORD_LINE = re.compile(
    r"(?:^|\s)(?:password|passwd|pwd|密码|口令)\s*[:：=]\s*(\S+)", re.IGNORECASE
)
ACCOUNT = re.compile(r"\b(root|ubuntu|admin|administrator)\b", re.IGNORECASE)
QUERY_ACCOUNT = re.compile(r"(administrator|ubuntu|admin|root)", re.IGNORECASE)
HOST_ALIAS = re.compile(r"([\u4e00-\u9fffA-Za-z0-9_-]{2,24}?)的\s*(?:ssh|root|密码)", re.IGNORECASE)
USERNAME_FIELD = re.compile(r"username|用户名|登录名", re.IGNORECASE)
USERNAME_LINE = re.compile(r"^\s*(?:username|用户名|登录名)\s*[:：=]\s*(\S+)", re.IGNORECASE)
SSH_PASSWORD_LINE = re.compile(r"^\s*ssh\s*(?:密码|password|passwd|pwd)\s*[:：=]\s*(\S+)", re.IGNORECASE)
SSH_PASSWORD_QUERY = re.compile(r"ssh\s*的?\s*(?:密码|password|passwd|pwd)", re.IGNORECASE)
FILE_MENTION = re.compile(r"[^\s，,。？！?]*\.(?:txt|md|pdf|docx?|xlsx?)\s*(?:中的|里的|中|里|内)?", re.IGNORECASE)
FILE_STEM_MENTION = re.compile(r"[A-Za-z0-9_-]{2,40}文档(?:中|里|内)?", re.IGNORECASE)


def _canonical(value: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", value).lower()


def _clean_alias(value: str) -> str:
    value = FILE_MENTION.sub(" ", value)
    value = FILE_STEM_MENTION.sub(" ", value).strip(" 在中里内：:,，。\"'《》 ")
    value = re.sub(r"\s*(?:环境|面板)\s*$", "", value)
    return _canonical(value)


def username_lookup_query(query: str) -> bool:
    """Keep host-specific account identifiers in the local evidence path."""
    return _username_alias(query) is not None


def _requested_alias(prefix: str) -> str | None:
    prefix = re.sub(r"的\s*$", "", prefix)
    parts = [part.strip() for part in prefix.split("的") if part.strip()]
    if len(parts) > 1:
        tail = parts[-1]
        prefix = (
            parts[-2] + tail
            if re.fullmatch(r"(?:生产|测试|开发|demo)环境", tail, re.IGNORECASE)
            and not re.search(r"文档|文件|\.txt|\.md", parts[-2], re.IGNORECASE)
            else tail
        )
    alias = _clean_alias(prefix)
    return alias or None


def _username_alias(query: str) -> str | None:
    match = USERNAME_FIELD.search(query)
    if not match or not re.search(r"的\s*$", query[:match.start()]):
        return None
    return _requested_alias(query[:match.start()])


def username_evidence(query: str, evidence: list[dict]) -> list[dict]:
    """Exclude generic username mentions outside the requested host's records."""
    alias = _username_alias(query)
    if not alias:
        return []
    selected = []
    for item in evidence:
        for block in re.split(r"\n\s*\n", item["text"]):
            lines = block.splitlines()
            if lines and alias in _canonical(lines[0]) and any(USERNAME_LINE.search(line) for line in lines):
                selected.append(item)
                break
    return selected


def _escape_markdown(value: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|>])", r"\\\1", value)


def _local_username_answer(query: str, evidence: list[dict]) -> str:
    alias = _username_alias(query)
    wants_ssh_password = SSH_PASSWORD_QUERY.search(query) is not None
    candidates = []
    for number, item in enumerate(evidence, 1):
        for block in re.split(r"\n\s*\n", item["text"]):
            lines = block.splitlines()
            if not lines or not alias or alias not in _canonical(lines[0]):
                continue
            heading = lines[0].strip().rstrip("：:")
            ssh_passwords = [
                match.group(1) for line in lines[1:]
                if (match := SSH_PASSWORD_LINE.search(line))
            ]
            for line in lines[1:]:
                match = USERNAME_LINE.search(line)
                if match:
                    candidates.append((heading, match.group(1), number,
                                       tuple(dict.fromkeys(ssh_passwords))))
    unique = list(dict.fromkeys(candidates))
    if not unique:
        return f"没有找到与“{alias or '所问环境'}”明确对应的 username 原文。"
    if len(unique) == 1:
        heading, value, number, ssh_passwords = unique[0]
        answer = f"“{heading}”记录的 username 是：`{_escape_markdown(value)}`。[{number}]"
        if wants_ssh_password:
            answer += (
                f" SSH 密码是：`{_escape_markdown(ssh_passwords[0])}`。[{number}]"
                if len(ssh_passwords) == 1 else " SSH 密码没有唯一、明确的原文记录。"
            )
        return answer
    return "找到多个名称包含“{}”的环境，请按环境核对：\n".format(alias) + "\n".join(
        f"- “{heading}”的 username：`{_escape_markdown(value)}`。[{number}]"
        + (f" SSH 密码：`{_escape_markdown(ssh_passwords[0])}`。[{number}]"
           if wants_ssh_password and len(ssh_passwords) == 1 else "")
        for heading, value, number, ssh_passwords in unique
    )


def _local_ssh_password_answer(query: str, evidence: list[dict]) -> str:
    match = SSH_PASSWORD_QUERY.search(query)
    alias = _requested_alias(query[:match.start()]) if match else None
    candidates = []
    for number, item in enumerate(evidence, 1):
        for block in re.split(r"\n\s*\n", item["text"]):
            lines = block.splitlines()
            if not lines or (alias and alias not in _canonical(lines[0])):
                continue
            heading = lines[0].strip().rstrip("：:")
            for line in lines[1:]:
                password = SSH_PASSWORD_LINE.search(line)
                if password:
                    candidates.append((heading, password.group(1), number))
    unique = list(dict.fromkeys(candidates))
    if len(unique) == 1:
        heading, value, number = unique[0]
        return f"“{heading}”记录的 SSH 密码是：`{_escape_markdown(value)}`。[{number}]"
    if unique:
        return "存在多条 SSH 密码记录，请先指定环境。" + "".join(
            f" “{heading}”[{number}]" for heading, _, number in unique
        )
    return f"没有找到与“{alias or '所问环境'}”明确对应的 SSH 密码原文。"


def local_credential_answer(query: str, evidence: list[dict]) -> str:
    """Answer only a unique account/host match; never infer an alias from an IP."""
    if username_lookup_query(query):
        return _local_username_answer(query, evidence)
    if SSH_PASSWORD_QUERY.search(query) and not QUERY_ACCOUNT.search(query):
        return _local_ssh_password_answer(query, evidence)
    # Chinese characters are Unicode word characters, so \broot\b misses “的root密码”.
    account_match = QUERY_ACCOUNT.search(query)
    account = account_match.group(1).lower() if account_match else None
    alias_match = HOST_ALIAS.search(query)
    alias = _clean_alias(alias_match.group(1)) if alias_match else None
    candidates = []
    related = []
    for number, item in enumerate(evidence, 1):
        # One parsed chunk can contain many servers. Blank lines delimit the
        # record blocks in notes such as readme.txt; do not join their secrets.
        blocks = re.split(r"\n\s*\n", item["text"])
        for block in blocks:
            accounts = {found.lower() for found in ACCOUNT.findall(block)}
            if account and (account not in accounts or len(accounts) > 1):
                continue
            for line in block.splitlines():
                match = PASSWORD_LINE.search(line)
                if not match:
                    continue
                related.append(number)
                if alias and alias not in _canonical(block.splitlines()[0]):
                    continue
                value = match.group(1).strip("`\"'")
                # A multiword explanation is not a password value we can safely quote.
                if not value or len(value) > 100:
                    continue
                candidates.append((value, number))

    citation = "、".join(f"[{number}]" for number in dict.fromkeys(related).keys())
    label = f"{alias}的 {account} SSH" if alias and account else f"{account} SSH" if account else "所问"
    if alias and related and not candidates:
        return (
            f"没有找到能确认是{label}密码的原文。检索到相近的账号凭据{citation}，"
            f"但来源没有把它与“{alias}”明确对应；不能据此给出该主机的密码。"
        )
    unique = {(value, number) for value, number in candidates}
    if len(unique) == 1:
        value, number = unique.pop()
        escaped = _escape_markdown(value)
        return f"本地原文记录的{label}密码是：{escaped}。[{number}]"
    if unique:
        numbers = "、".join(f"[{number}]" for number in sorted({number for _, number in unique}))
        return f"找到多条可能的{label}密码记录{numbers}，无法唯一确定，请按主机和账号核对原文。"
    return f"没有找到明确记录{label}密码的有效原文。" + (f"相近片段见{citation}。" if citation else "")
