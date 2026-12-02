"""Server-side function node for support.orch: takes the answer text and returns it signed."""


def sign(answer):
    if isinstance(answer, dict):
        answer = "\n\n".join(str(v) for v in answer.values())
    return f"{answer}\n\n— QNB 지원팀"
