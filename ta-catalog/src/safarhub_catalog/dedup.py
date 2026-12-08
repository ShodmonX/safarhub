import hashlib
import json
import unicodedata


def normalized(value):
    value = unicodedata.normalize("NFKC", value)
    for char in "‘’ʻʼ`":
        value = value.replace(char, "'")
    return " ".join(value.casefold().split())


def fingerprint(text, scope, language, parser_version):
    key = [normalized(text), scope, language, parser_version]
    return hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
