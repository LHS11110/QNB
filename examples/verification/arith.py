# Lean 정형 검증 예제 (Python)
#
# 각 함수는 Arith.lean의 Lean 모델 · 정리와 1대1로 짝을 이룹니다.
#
#   함수        Lean 정리                 증명하는 성질
#   clamp       clamp_spec               lo ≤ hi 이면 결과는 [lo, hi] 안
#   abs_diff    abs_diff_spec            인자 순서와 무관하고 음수가 아님
#   max3        max3_spec                세 값 모두 이상이며 그중 하나와 같음
#   sum_to      sum_to_spec              2 · (1 + … + n) = n · (n + 1)   (반복문 불변식)
#   gcd         gcd_spec                 유클리드 반복문의 결과 = Nat.gcd a b
#   is_even     (연결 안 함)             → "미검증"으로 남는 예
#
# IDE에서 연결하기: 이 파일을 열고 "⑂ 분기 분석" 탭의 함수 카드 → Lean 파일 경로에
# /…/Arith.lean, 정리 이름에 clamp_spec 등을 넣고 "연결하고 검증". 통과하면 함수 정의 바로 위에
# 초록색 ✓가 뜹니다. 함수를 고치면 체크가 사라지고 "함수 변경됨"으로 바뀌어 다시 검증해야 합니다.
#
# MCP 에이전트에서는:
#   qnb_verify_function(path="/…/arith.py", function="clamp", lean_path="/…/Arith.lean", lean_decl="clamp_spec")
#
# 주의: Lean 정리는 함수의 "모델"에 대해 증명됩니다. 모델이 함수와 같은 일을 하는지(대응)는
# 사람이 확인해야 하므로, 모델을 함수와 같은 구조(같은 분기, 반복문은 같은 꼬리 재귀)로 적었습니다.


def clamp(x: int, lo: int, hi: int) -> int:
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def abs_diff(a: int, b: int) -> int:
    if a > b:
        return a - b
    return b - a


def max3(a: int, b: int, c: int) -> int:
    m = b if b > a else a
    if c > m:
        return c
    return m


def sum_to(n: int) -> int:
    """1 + 2 + … + n (n ≥ 0)."""
    total = 0
    i = 0
    while i < n:
        total = total + (i + 1)
        i = i + 1
    return total


def gcd(a: int, b: int) -> int:
    """유클리드 호제법 (a, b ≥ 0)."""
    while b != 0:
        t = b
        b = a % b
        a = t
    return a


def is_even(n: int) -> bool:
    return n % 2 == 0
