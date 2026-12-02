# Z3 분기 · 반복문 분석 예제 (Python)
#
# IDE에서 이 파일을 열고 오른쪽 시각화 패널의 "⑂ 분기 분석" 탭에서 "Z3로 분석"을 누르세요.
# 각 줄 끝의 [z3: …] 주석은 분석기가 내놓아야 하는 판정입니다 (tests/test_examples.py가 확인합니다).
#   both        참 · 거짓 모두 가능 (각각을 만드는 입력이 함께 표시됨)
#   always      항상 참 → else 쪽은 죽은 코드
#   never       항상 거짓 → 본문은 죽은 코드
#   unreachable 이 조건문까지 오는 입력이 없음
#   loop …      반복문 종료 판정 (bounded: 횟수가 정해짐, ranking: 순위 함수로 종료 증명, never: 무한 루프 입력 존재)
#   warn …      0으로 나누기(div0) · 인덱스 범위(index) · assert 실패 가능


def grade(score: int) -> str:
    if score >= 90:                       # [z3: both]   90 이상/미만 입력이 각각 제시됩니다
        return "A"
    elif score >= 95:                     # [z3: never]  위 조건에 이미 걸러져 절대 참이 될 수 없음
        return "A+"
    elif score >= 80:                     # [z3: both]
        return "B"
    if score >= 80:                       # [z3: never]  여기까지 왔다면 score < 80
        return "unreachable B"
    return "C"


def contradictions(x: int, y: int) -> int:
    if x > 10 and x < 5:                  # [z3: never]  모순된 조건
        return 1
    if x * x < 0:                         # [z3: never]  제곱은 음수가 될 수 없음
        return 2
    if x > y:                             # [z3: both]
        if y >= x:                        # [z3: never]  바깥 조건 x > y 와 모순
            return 3
        if x != y:                        # [z3: always] x > y 이면 항상 x ≠ y
            return 4
    return 0


def early_exit(n: int) -> int:
    if n < 0:                             # [z3: both]
        return -1
    if n >= 0:                            # [z3: always] 음수는 위에서 이미 반환됨
        return n
    if n == 7:                            # [z3: unreachable] 위 if가 모든 경우에 반환하므로 도달 불가
        return 7
    return 0


def loops(n: int, xs: list[int]) -> int:
    total = 0
    for i in range(n):                    # [z3: loop ranking]  순위 함수 n - i 가 줄어들어 종료
        total += i
    k = 0
    while k != 10:                        # [z3: loop bounded]  정확히 5번 반복 (k = 0, 2, …, 10)
        k += 2
    j = 1
    while j != 10:                        # [z3: loop never]  j는 늘 홀수라 10이 될 수 없음 → 무한 루프
        j += 2
    return total


def countdown(x: int) -> int:
    steps = 0
    while x > 0:                          # [z3: loop ranking]
        x -= 3
        steps += 1
    if x > 0:                             # [z3: never]  반복문을 빠져나왔다면 x ≤ 0
        return -1
    return steps


def stuck(x: int) -> int:
    while x > 5:                          # [z3: loop never]  x가 바뀌지 않아 x > 5 이면 끝나지 않음
        x = x
    return x


def risky(a: int, xs: list[int]) -> int:
    q = 100 // (a - 3)                    # [z3: warn div0]  a = 3 이면 0으로 나누기
    if len(xs) > 0:                       # [z3: both]
        first = xs[0]                     # 길이 검사로 보호되어 경고 없음
    last = xs[a]                          # [z3: warn index]  a가 범위 밖일 수 있음
    return q + last
