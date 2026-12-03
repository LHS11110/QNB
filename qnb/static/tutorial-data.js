"use strict";

/* Tutorial content: track → chapters → steps → speech bubbles & tasks.
 *
 * track   : { id, label, icon, ext, intro, chapters }
 * chapter : { id, title, tag?, summary, file, code, extraFiles?, columns?, steps }
 * step    : { title, text, pane?, structMode?, jump?, columns?, focusFile?, runFile?, bubbles, task? }
 * bubble  : { at: "text" | ["text", nth], file?, text }
 *         | { target: name | "var:name", text }
 * task    : { prompt, questions?, check?(c) → true | false | "feedback", hint?, solution? }
 */
window.QNBTutorialData = (() => {
  const ran = (c) => c.ran || "먼저 ▶ 실행 · 시각화 버튼(또는 아래의 ▶ 실행)을 눌러 코드를 실행하세요.";
  const freshOut = (expected, hint) => (c) => {
    if (!c.fresh) return "코드를 고친 뒤 다시 실행하세요.";
    return c.stdout.includes(expected) || hint || `출력에 \`${expected}\`가 보여야 합니다. 지금 출력: ${c.stdout.trim() || "(없음)"}`;
  };
  const stripLeanComments = (code) => String(code || "")
    .replace(/\/-[\s\S]*?-\//g, " ")
    .replace(/--[^\n]*/g, " ");
  const hasSorry = (code) => /\bsorry\b/.test(stripLeanComments(code));
  const proved = (c) => {
    if (hasSorry(c.code)) return "아직 `sorry`가 남아 있습니다. 전술로 바꿔 보세요.";
    if (!c.fresh) return "증명을 고친 뒤 다시 실행해 Lean 커널 검증을 받으세요.";
    return c.ok || "Lean이 증명을 받아들이지 않았습니다. 오른쪽 목표(⊢)와 오류 메시지를 확인하세요.";
  };
  const leanDeclProved = (name) => (c) => {
    if (!c.fresh) return "증명을 작성한 뒤 ▶ 실행해 Lean 커널 검증을 받으세요.";
    if (!c.ok) return "Lean 오류가 있습니다. 오른쪽 목표(⊢)와 오류 메시지를 확인하세요.";
    const ok = (c.viz?.declarations || []).some((d) => d.name === name && d.kind === "theorem");
    return ok || `정리 \`${name}\`가 아직 커널 검증을 통과하지 못했습니다. 해당 정리의 \`sorry\`를 지우고 완결하세요.`;
  };
  const catProved = (name) => (c) => {
    if (!c.fresh) return "전술을 적은 뒤 다시 실행해 증명을 검증하세요.";
    const thm = (c.viz?.theorems || []).find((t) => t.name === name);
    if (!thm) return `정리 \`${name}\`를 찾지 못했습니다.`;
    return thm.verified || `\`${name}\`가 아직 Q.E.D.에 도달하지 못했습니다. 오른쪽 단계에서 남은 목표를 확인하세요.`;
  };

  /* ======================================================================
   * 1. PYTHON (변수 · 컬렉션 · 함수 · 구조체 · 클래스 · 라이브러리 · 그래프)
   * ====================================================================== */
  const python = {
    id: "python", label: "Python", icon: "🐍", ext: "py",
    intro: "변수 · 컬렉션 · 함수 · dataclass 구조체 · 클래스 · 모듈/라이브러리 · 그래프 탐색을 sys.settrace 한 줄 디버거로 배웁니다.",
    chapters: [
      {
        id: "py-01-variables", title: "1. 변수와 타입 · 연산자", tag: "변수 · 타입",
        summary: "대입 한 줄마다 변수 표의 값과 타입이 어떻게 바뀌는지 추적합니다.",
        file: "/tutorials/python/01_variables.py",
        code: String.raw`# 01. 변수, 타입, 재바인딩을 한 줄씩 관찰합니다.
price = 1200          # int
tax_rate = 0.1        # float
count = 3
subtotal = price * count
discount = subtotal // 10
total = subtotal - discount
is_bulk = count >= 3  # bool
message = f"합계 {total}원 (대량={is_bulk})"
print(message)
`,
        steps: [
          {
            title: "변수 이름표와 자료형",
            text: "파이썬의 `=`는 오른쪽 값을 계산해 왼쪽 **이름표(변수)**에 붙이는 대입입니다. 값의 종류에 따라 `int`, `float`, `bool`, `str` 타입이 결정됩니다.",
            bubbles: [
              { at: "price = 1200", text: "`int`(정수) 값을 `price`에 바인딩합니다." },
              { at: "discount = subtotal // 10", text: "`//`는 소수점을 버리는 **정수 몫 나눗셈**, `/`는 `float` 나눗셈입니다." },
              { target: "run", text: "**▶ 실행 · 시각화**를 눌러 한 줄씩 기록하며 실행합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "변수 표에서 값과 변화 확인",
            pane: "python",
            jump: (s) => s.line === 5,
            text: "오른쪽 패널은 실행 기록을 **되감기**하는 플레이어입니다. 5행(`subtotal = price * count`) 실행 직후 `subtotal`이 새로 생깁니다.",
            bubbles: [
              { target: "controls", text: "▶ 다음 단계 버튼이나 슬라이더로 한 줄씩 이동하세요." },
              { target: "stack", text: "현재 프레임의 변수 표에서 타입(`int`, `float`)과 값을 확인합니다." },
            ],
            task: {
              prompt: "`subtotal`이 `3600`으로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("subtotal") === 3600 || "변수 표에 subtotal = 3600이 나타나는 단계까지 이동하세요.",
            },
          },
          {
            title: "재바인딩과 불리언 표현식",
            pane: "python",
            text: "`is_bulk = count >= 3`은 비교 결과를 `bool`(`True`/`False`)로 저장합니다. `total`은 `subtotal - discount` 결과인 3240이 됩니다.",
            bubbles: [
              { at: "total = subtotal - discount", text: "우변 `3600 - 360`을 먼저 계산한 뒤 `total`에 대입합니다." },
              { at: "is_bulk = count >= 3", text: "조건식 자체도 값(`True`)이므로 변수에 담을 수 있습니다." },
              { target: "explain", text: "변화 칩(`+ 새 변수`, `값 변경`)을 확인하세요." },
            ],
            task: {
              prompt: "`is_bulk`가 `True`로 저장된 단계까지 이동하세요.",
              check: (c) => c.local("is_bulk") === true || "is_bulk = True가 보이는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 개수 바꾸어 검증하기",
            text: "`count`를 바꾸면 `subtotal`, `discount`, `total`, `is_bulk`가 모두 달라집니다.",
            bubbles: [{ at: "count = 3", text: "`3`을 `5`로 바꾸고 다시 실행해 보세요." }],
            task: {
              prompt: "`count`를 `5`로 고치고 실행해 `합계 5400원 (대량=True)`가 출력되게 하세요.",
              check: freshOut("합계 5400원 (대량=True)"),
              hint: "1200 × 5 = 6000, 할인 600 → 5400원입니다.",
              solution: ["count = 3", "count = 5"],
            },
          },
        ],
      },
      {
        id: "py-02-collections", title: "2. 컬렉션과 반복 (list · dict · set)", tag: "컬렉션 · 반복",
        summary: "리스트, 딕셔너리, 집합이 힙 상자 그림에서 자라고 바뀌는 과정을 따라갑니다.",
        file: "/tutorials/python/02_collections.py",
        code: String.raw`# 02. 리스트, 집합, 딕셔너리를 함께 써서 점수를 분류합니다.
scores = [82, 95, 70, 95, 88]
passed = []
seen = set()
freq = {}

for s in scores:
    seen.add(s)
    freq[s] = freq.get(s, 0) + 1
    if s >= 85:
        passed.append(s)

print("passed=", passed, "unique=", len(seen), "count95=", freq.get(95, 0))
`,
        steps: [
          {
            title: "세 가지 핵심 컬렉션",
            text: "`list`는 순서 있는 목록, `set`은 중복 없는 집합, `dict`는 키→값 매핑 표입니다. 세 컨테이너 모두 힙(Heap)에 만들어집니다.",
            bubbles: [
              { at: "scores = [82, 95, 70, 95, 88]", text: "인덱스 0~4에 5개 점수가 순서대로 들어 있습니다." },
              { at: "seen = set()", text: "95가 두 번 나와도 집합에는 한 번만 남습니다." },
              { at: "freq = {}", text: "점수별 등장 횟수를 기록하는 빈 딕셔너리입니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "자료구조 그림으로 힙 관찰하기",
            pane: "python", structMode: "structure",
            jump: (s) => s.line === 8,
            text: "오른쪽 **자료구조** 그림에서 `scores`, `passed`, `seen`, `freq`가 각기 다른 힙 상자를 가리키는 화살표를 확인하세요.",
            bubbles: [
              { target: "structure", text: "반복할 때마다 `seen`과 `passed` 상자가 커지고 `freq` 표의 값이 갱신됩니다." },
              { at: "freq[s] = freq.get(s, 0) + 1", text: "`get(s, 0)`은 키가 없을 때 기본값 0을 돌려줍니다." },
            ],
            task: {
              prompt: "`passed` 리스트에 원소가 **2개**(`95, 95`) 들어간 순간을 찾으세요.",
              check: (c) => c.len("passed") === 2 || "passed 길이가 2가 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 합격 기준 바꾸기",
            text: "조건문 기준 `85`를 `80`으로 낮추면 82도 `passed`에 포함됩니다.",
            bubbles: [{ at: "if s >= 85:", text: "`85`를 `80`으로 바꾸어 보세요." }],
            task: {
              prompt: "합격 기준을 `80`으로 고치고 실행해 `passed= [82, 95, 95, 88]`가 출력되게 하세요.",
              check: freshOut("passed= [82, 95, 95, 88]"),
              solution: ["if s >= 85:", "if s >= 80:"],
            },
          },
        ],
      },
      {
        id: "py-03-functions", title: "3. 함수 · 스코프 · 재귀 스택", tag: "함수 · 호출 스택",
        summary: "매개변수 기본값, 튜플 반환, 지역 스코프, 재귀 스택 프레임을 추적합니다.",
        file: "/tutorials/python/03_functions.py",
        code: String.raw`# 03. 함수의 매개변수, 지역 변수 격리, 재귀 호출 스택
def clip_score(value, low=0, high=100):
    bounded = max(low, min(high, value))
    changed = (bounded != value)
    return bounded, changed

def factorial(n):
    if n <= 1:
        return 1
    return n * factorial(n - 1)

val, was_clipped = clip_score(125)
fact4 = factorial(4)
print(f"val={val} clipped={was_clipped} fact={fact4}")
`,
        steps: [
          {
            title: "함수 정의와 기본 인자",
            text: "`def`는 함수 객체를 만들기만 하고, 호출(`clip_score(125)`) 시 새 스택 프레임이 열립니다. `low=0, high=100`은 생략 가능한 **기본값**입니다.",
            bubbles: [
              { at: "def clip_score(value, low=0, high=100):", text: "호출 시 `low`, `high`를 생략하면 각각 0과 100이 들어갑니다." },
              { at: "return bounded, changed", text: "여러 값을 쉼표로 반환하면 튜플로 묶여 언패킹됩니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "호출과 반환 흐름 보기",
            pane: "python",
            jump: (s) => s.event === "call" && s.func === "clip_score",
            text: "`clip_score`가 실행되는 동안 스택 맨 위에 새 카드가 생기고, `return` 시 `(100, True)` 반환값과 함께 카드가 닫힙니다.",
            bubbles: [
              { target: "stack", text: "`bounded`, `changed`는 `clip_score` 프레임 안에만 존재하는 지역 변수입니다." },
              { target: "explain", text: "RETURN 단계에서 반환값을 확인하세요." },
            ],
            task: {
              prompt: "`factorial(1)`까지 재귀 호출이 4단계 깊이로 쌓인 순간을 찾으세요.",
              check: (c) => (c.depth >= 5 && c.local("n") === 1) || "스택에 factorial 프레임이 4개 쌓여 n = 1인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 재귀 입력 바꾸기",
            text: "`factorial(4)`를 `factorial(5)`로 바꾸어 120을 계산해 봅시다.",
            bubbles: [{ at: "fact4 = factorial(4)", text: "`4`를 `5`로 바꾸어 보세요." }],
            task: {
              prompt: "출력에 `fact=120`이 포함되도록 수정하고 실행하세요.",
              check: freshOut("fact=120"),
              solution: ["factorial(4)", "factorial(5)"],
            },
          },
        ],
      },
      {
        id: "py-04-structs", title: "4. 구조체 (@dataclass · NamedTuple)", tag: "구조체 · dataclass",
        summary: "관련 필드를 묶는 불변 NamedTuple과 가변 @dataclass 구조체를 힙 카드로 봅니다.",
        file: "/tutorials/python/04_structs.py",
        code: String.raw`# 04. 데이터를 묶는 파이썬 구조체: NamedTuple과 @dataclass
from dataclasses import dataclass
from typing import NamedTuple

class Point(NamedTuple):
    x: int
    y: int

@dataclass
class Item:
    name: str
    price: int
    qty: int = 1

    def subtotal(self) -> int:
        return self.price * self.qty

origin = Point(3, 4)
book = Item("Category", 18000, 2)
book.qty += 1
total = book.subtotal()
dist2 = origin.x ** 2 + origin.y ** 2
print(f"dist2={dist2} total={total}")
`,
        steps: [
          {
            title: "불변 튜플 구조체 vs 가변 dataclass",
            text: "`NamedTuple`은 필드 수정이 불가능한 경량 구조체이고, `@dataclass`는 `__init__`·`__repr__`를 자동 생성하며 필드 수정과 메서드를 지원합니다.",
            bubbles: [
              { at: "class Point(NamedTuple):", text: "좌표 `(x, y)`처럼 변하지 않을 값 묶음에 알맞습니다." },
              { at: "@dataclass", text: "데코레이터가 필드 선언을 보고 생성자를 자동으로 만들어 줍니다." },
              { at: "book.qty += 1", text: "`Item` 인스턴스의 `qty` 필드를 2에서 3으로 직접 바꿉니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "힙 카드에서 필드 확인하기",
            pane: "python", structMode: "structure",
            jump: (s) => s.line === 21,
            text: "오른쪽 **자료구조**와 **힙** 영역에서 `book` 객체의 `name`, `price`, `qty` 필드가 어떻게 저장되어 있는지 확인하세요.",
            bubbles: [
              { target: "heap", text: "`Item` 카드에 각 필드 이름과 현재 값이 표로 나타납니다." },
              { target: "structure", text: "변수 `book`이 힙의 `Item` 구조체 상자를 화살표로 가리킵니다." },
            ],
            task: {
              prompt: "`book.qty`가 `3`으로 바뀐 단계까지 이동하세요.",
              check: (c) => c.field("book", "qty") === 3 || "book의 qty 필드가 3이 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 할인 적용된 합계",
            text: "`book`의 단가를 조정하거나 수량을 바꿔 총액을 검증해 보세요.",
            bubbles: [{ at: 'book = Item("Category", 18000, 2)', text: "수량 인자 `2`를 `3`으로 바꾸면 `qty += 1` 뒤 4권이 됩니다." }],
            task: {
              prompt: "`book`의 초기 수량을 `3`으로 바꿔 출력이 `dist2=25 total=72000`이 되게 하세요.",
              check: freshOut("dist2=25 total=72000"),
              solution: ['Item("Category", 18000, 2)', 'Item("Category", 18000, 3)'],
            },
          },
        ],
      },
      {
        id: "py-05-classes", title: "5. 클래스 · 캡슐화 · 상속", tag: "클래스 · 상속",
        summary: "self 참조, private 규약(_balance), super() 상속과 메서드 오버라이딩을 추적합니다.",
        file: "/tutorials/python/05_classes.py",
        code: String.raw`# 05. 클래스의 상태 캡슐화와 상속(super)
class Account:
    def __init__(self, owner, balance=0):
        self.owner = owner
        self._balance = balance

    def deposit(self, amount):
        if amount > 0:
            self._balance += amount

    def balance(self):
        return self._balance

class RewardAccount(Account):
    def __init__(self, owner, balance=0, bonus_rate=10):
        super().__init__(owner, balance)
        self.bonus_rate = bonus_rate

    def deposit(self, amount):
        bonus = (amount * self.bonus_rate) // 100
        super().deposit(amount + bonus)

acc = RewardAccount("Min", 1000, 10)
acc.deposit(500)
print(f"{acc.owner}:{acc.balance()}")
`,
        steps: [
          {
            title: "클래스 계층과 super()",
            text: "`RewardAccount`는 `Account`를 상속받아 `deposit`을 **재정의(override)**합니다. `super()`로 부모 클래스의 초기화와 입금 로직을 재사용합니다.",
            bubbles: [
              { at: "class RewardAccount(Account):", text: "괄호 안에 부모 클래스를 적어 상속합니다." },
              { at: "super().__init__(owner, balance)", text: "부모의 `__init__`을 호출해 `owner`와 `_balance`를 설정합니다." },
              { at: "super().deposit(amount + bonus)", text: "보너스를 더한 금액을 부모 `Account.deposit`에 넘깁니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "self가 가리키는 같은 객체",
            pane: "python",
            jump: (s) => s.event === "call" && s.func === "deposit",
            text: "`acc.deposit(500)`을 호출하면 `RewardAccount.deposit`이 먼저 불리고, 그 안에서 `Account.deposit`이 불립니다. 두 프레임의 `self`는 모두 `acc`와 같은 객체입니다.",
            bubbles: [
              { target: "stack", text: "두 `deposit` 프레임의 `self` 객체 ID가 동일한지 확인하세요." },
              { target: "heap", text: "힙의 `RewardAccount` 카드에서 `_balance` 변화를 확인합니다." },
            ],
            task: {
              prompt: "`self._balance`가 `1550`이 된 순간을 찾으세요.",
              check: (c) => c.field("self", "_balance") === 1550 || c.field("acc", "_balance") === 1550 || "_balance가 1550이 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 보너스율 변경하기",
            text: "보너스율 `10`을 `20`으로 올려 다형성 동작을 검증하세요.",
            bubbles: [{ at: 'acc = RewardAccount("Min", 1000, 10)', text: "세 번째 인자 `10`을 `20`으로 바꾸어 보세요." }],
            task: {
              prompt: "보너스율을 `20`으로 바꿔 출력이 `Min:1600`이 되게 하세요.",
              check: freshOut("Min:1600"),
              solution: ['RewardAccount("Min", 1000, 10)', 'RewardAccount("Min", 1000, 20)'],
            },
          },
        ],
      },
      {
        id: "py-06-stdlib", title: "6. 표준 라이브러리와 모듈 분리", tag: "라이브러리 · 2열",
        summary: "collections·heapq 표준 라이브러리와 직접 분리한 모듈을 2열로 열어 함께 추적합니다.",
        file: "/tutorials/python/06_stdlib.py",
        extraFiles: [
          {
            file: "/tutorials/python/metrics_lib.py",
            code: String.raw`# metrics_lib.py — 재사용 가능한 통계 유틸리티 모듈
import heapq
import math

def top_k_words(counts, k=2):
    # (-빈도, 단어) 형태로 최소 힙에서 상위 k개를 뽑습니다.
    return heapq.nsmallest(k, counts.keys(), key=lambda w: (-counts[w], w))

def rms(values):
    if not values:
        return 0.0
    mean_sq = sum(v * v for v in values) / len(values)
    return round(math.sqrt(mean_sq), 2)
`,
          },
        ],
        columns: ["/tutorials/python/metrics_lib.py", "/tutorials/python/06_stdlib.py"],
        steps: [
          {
            title: "2열로 모듈과 실행 파일 함께 보기",
            text: "왼쪽 1열에는 재사용 모듈 `metrics_lib.py`가, 오른쪽 2열에는 이를 `import`해 쓰는 `06_stdlib.py`가 열렸습니다. 표준 라이브러리(`collections.Counter`, `heapq`, `math`)와 사용자 모듈의 결합을 확인하세요.",
            bubbles: [
              { at: "from collections import Counter", file: "/tutorials/python/06_stdlib.py", text: "표준 라이브러리 `Counter`는 원소별 빈도를 자동으로 셉니다." },
              { at: "import metrics_lib", file: "/tutorials/python/06_stdlib.py", text: "같은 폴더의 `metrics_lib.py` 모듈을 불러옵니다." },
              { at: "def top_k_words(counts, k=2):", file: "/tutorials/python/metrics_lib.py", text: "표준 라이브러리 `heapq`를 감싼 헬퍼 함수입니다." },
            ],
            task: { prompt: "`06_stdlib.py`를 실행하세요.", check: ran },
          },
          {
            title: "다른 파일의 함수로 진입하기",
            pane: "python",
            jump: (s) => s.func === "top_k_words",
            text: "`metrics_lib.top_k_words`를 호출하면 디버거가 **모듈 파일 안으로** 들어가 스택 프레임과 파일 위치를 함께 추적합니다.",
            bubbles: [
              { target: "stack", text: "맨 위 프레임이 `metrics_lib.py`의 `top_k_words`, 아래가 `06_stdlib.py`입니다." },
              { target: "stdout", text: "상위 단어와 제곱평균제곱근(RMS)이 출력됩니다." },
            ],
            task: {
              prompt: "`top_k_words` 프레임 안으로 들어간 단계까지 이동하세요.",
              check: (c) => c.step?.func === "top_k_words" || "top_k_words 함수 호출 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 상위 3개 단어 뽑기",
            text: "`top_k_words(counts, 2)`의 인자 `k`를 `3`으로 바꾸어 상위 3개 단어를 출력하세요.",
            bubbles: [{ at: "top2 = metrics_lib.top_k_words(counts, 2)", file: "/tutorials/python/06_stdlib.py", text: "`2`를 `3`으로 바꾸세요." }],
            task: {
              prompt: "`k=3`으로 고치고 실행해 출력에 `['cat', 'dog', 'ant']`가 나오게 하세요.",
              check: freshOut("['cat', 'dog', 'ant']"),
              solution: ["top_k_words(counts, 2)", "top_k_words(counts, 3)"],
            },
          },
        ],
        code: String.raw`# 06. 표준 라이브러리(Counter) + 사용자 모듈(metrics_lib) 활용
from collections import Counter
import metrics_lib

words = ["cat", "dog", "cat", "ant", "dog", "cat"]
counts = Counter(words)
top2 = metrics_lib.top_k_words(counts, 2)
score_rms = metrics_lib.rms([3, 4, 5])
print("top=", top2, "rms=", score_rms)
`,
      },
      {
        id: "py-07-graph", title: "7. 그래프와 너비 우선 탐색", tag: "알고리즘 · 그래프",
        summary: "딕셔너리 인접 리스트를 그래프 G = (V, E)로 보고, 큐와 방문 집합의 변화를 따라갑니다.",
        file: "/tutorials/python/07_bfs.py",
        code: String.raw`# 07. 딕셔너리로 만든 그래프를 너비 우선(BFS)으로 탐색합니다.
from collections import deque

graph = {"A": ["B", "C"], "B": ["D"], "C": ["D"], "D": []}
visited = set()
queue = deque(["A"])
order = []
while queue:
    node = queue.popleft()
    if node in visited:
        continue
    visited.add(node)
    order.append(node)
    for nxt in graph[node]:
        queue.append(nxt)
print(order)
`,
        steps: [
          {
            title: "인접 리스트와 큐",
            text: "`graph`의 각 키는 **정점**, 값 리스트는 이웃(**간선**)입니다. `deque`는 앞쪽 꺼내기 `popleft()`가 O(1)인 표준 라이브러리 큐입니다.",
            bubbles: [
              { at: "graph = {", text: "A → B, A → C, B → D, C → D 간선으로 이루어진 그래프입니다." },
              { at: "queue = deque", text: "먼저 넣은 정점을 먼저 꺼내는 FIFO 대기줄입니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "그래프 보기로 전환",
            pane: "python", structMode: "graph",
            jump: (s) => s.line === 9,
            text: "오른쪽 패널이 **그래프** 보기로 전환되었습니다. 방문 완료, 큐 대기, 현재 정점이 색으로 구분됩니다.",
            bubbles: [
              { target: "structure", text: "정점 색 변화와 큐 대기 순서를 단계별로 따라가 보세요." },
              { target: "graph-toggle", text: "**자료구조 / 그래프** 버튼으로 보기를 언제든 바꿀 수 있습니다." },
            ],
            task: {
              prompt: "`visited`에 정점이 3개 들어간 순간을 찾으세요.",
              check: (c) => c.len("visited") === 3 || "visited 집합 크기가 3이 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 정점 E 추가",
            text: "D에서 E로 가는 간선을 추가해 탐색 순서를 검증하세요.",
            bubbles: [{ at: "graph = {", text: '`\"D\": []`를 `\"D\": [\"E\"], \"E\": []`로 바꾸어 보세요.' }],
            task: {
              prompt: "D → E 간선을 추가하고 실행해 `['A', 'B', 'C', 'D', 'E']`가 출력되게 하세요.",
              check: freshOut("['A', 'B', 'C', 'D', 'E']"),
              solution: ['"D": []}', '"D": ["E"], "E": []}'],
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 2. C++ (변수·포인터 · 함수 · 구조체 · 클래스 · STL/헤더 2열 · 연결 리스트)
   * ====================================================================== */
  const cpp = {
    id: "cpp", label: "C++", icon: "⚙️", ext: "cpp",
    intro: "변수 · 포인터/참조 · 함수 전달 방식 · struct · class · STL & 헤더(2열) · 동적 메모리를 GDB 한 줄 추적으로 배웁니다.",
    chapters: [
      {
        id: "cpp-01-pointers", title: "1. 변수 · 포인터 · 참조", tag: "변수 · 포인터",
        summary: "정적 타입 변수, 주소 연산자(&), 역참조(*), 참조 별명(&)을 GDB로 추적합니다.",
        file: "/tutorials/cpp/01_vars_pointers.cpp",
        code: String.raw`#include <iostream>

void addTen(int* p) {
    *p += 10;
}

int main() {
    int score = 50;
    int* ptr = &score;
    addTen(ptr);
    int& alias = score;
    alias *= 2;
    std::cout << score << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "메모리 주소와 역참조",
            text: "`&score`는 `score`가 저장된 **메모리 주소**입니다. `int* ptr`은 그 주소를 담고, `*p`는 주소를 따라가 실제 값을 읽고 씁니다.",
            bubbles: [
              { at: "int* ptr = &score;", text: "`ptr`이 `score`의 주소를 가리킵니다." },
              { at: "*p += 10;", text: "다른 함수 안에서도 주소를 통해 `main`의 `score`를 직접 바꿉니다." },
            ],
            task: { prompt: "코드를 실행하세요 (`g++ -g` 컴파일 후 GDB 추적).", check: ran },
          },
          {
            title: "포인터 화살표 추적하기",
            pane: "python",
            jump: (s) => s.event === "call" && s.func === "addTen",
            text: "`addTen` 프레임의 `p`는 `main`의 `score` 주소를 가리킵니다.",
            bubbles: [
              { target: "var:p", text: "포인터 `p`의 주소와 역참조된 값을 확인하세요." },
              { target: "stack", text: "`*p += 10;` 다음 단계에서 `main`의 `score`가 60으로 바뀌는지 봅니다." },
            ],
            task: {
              prompt: "`score`가 `60`이 된 단계까지 이동하세요.",
              check: (c) => c.local("score") === 60 || "score = 60인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 역산으로 초깃값 정하기",
            text: "`(x + 10) * 2 = 100`이 되도록 초깃값 `score`를 바꾸세요.",
            bubbles: [{ at: "int score = 50;", text: "`50`을 알맞은 값으로 바꾸세요." }],
            task: {
              prompt: "출력이 `100`이 되게 수정하고 실행하세요.",
              check: freshOut("100"),
              solution: ["int score = 50;", "int score = 40;"],
            },
          },
        ],
      },
      {
        id: "cpp-02-functions", title: "2. 함수 · 전달 방식 · 재귀", tag: "함수 · 전달 방식",
        summary: "값 전달(T), 참조 전달(T&), 읽기 전용 참조(const T&)와 유클리드 호제법 재귀를 비교합니다.",
        file: "/tutorials/cpp/02_functions.cpp",
        code: String.raw`#include <iostream>
#include <string>

void bumpByValue(int x) { x += 10; }
void bumpByRef(int& x) { x += 10; }

int gcd(int a, int b) {
    if (b == 0) return a;
    return gcd(b, a % b);
}

int main() {
    int n = 5;
    bumpByValue(n);
    bumpByRef(n);
    int g = gcd(48, 18);
    std::string tag = "ok";
    std::cout << tag << " n=" << n << " gcd=" << g << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "값 전달 vs 참조 전달",
            text: "`bumpByValue(n)`은 **복사본**만 바꾸므로 `main`의 `n`은 그대로입니다. 반면 `bumpByRef(int& x)`는 원본 `n` 자체를 바꿉니다.",
            bubbles: [
              { at: "void bumpByValue(int x)", text: "`x`는 `n`의 복사본입니다. 함수가 끝나면 사라집니다." },
              { at: "void bumpByRef(int& x)", text: "`int&`는 호출한 쪽 변수의 별명이므로 `n`이 5 → 15로 바뀝니다." },
              { at: "int gcd(int a, int b)", text: "최대공약수를 구하는 재귀 함수입니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "스택에서 복사 vs 원본 비교하기",
            pane: "python",
            jump: (s) => s.event === "call" && s.func === "gcd",
            text: "`bumpByValue` 뒤에는 `n`이 여전히 5이고 `bumpByRef` 뒤에 15가 됩니다. 이어서 `gcd(48, 18)` → `gcd(18, 12)` → `gcd(12, 6)` → `gcd(6, 0)`으로 스택이 쌓입니다.",
            bubbles: [
              { target: "stack", text: "`gcd` 프레임마다 `(a, b)` 쌍이 어떻게 작아지는지 확인하세요." },
            ],
            task: {
              prompt: "`gcd`의 기저 사례(`b == 0`, `a == 6`)에 도달한 단계를 찾으세요.",
              check: (c) => (c.step?.func === "gcd" && c.local("b") === 0 && c.local("a") === 6) || "gcd(6, 0) 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 최대공약수 인자 바꾸기",
            text: "`gcd(48, 18)`을 `gcd(60, 24)`로 바꾸어 `gcd=12`가 출력되게 하세요.",
            bubbles: [{ at: "int g = gcd(48, 18);", text: "`48, 18`을 `60, 24`로 바꾸세요." }],
            task: {
              prompt: "출력이 `ok n=15 gcd=12`가 되게 고치고 실행하세요.",
              check: freshOut("ok n=15 gcd=12"),
              solution: ["gcd(48, 18)", "gcd(60, 24)"],
            },
          },
        ],
      },
      {
        id: "cpp-03-structs", title: "3. 구조체 (struct)와 멤버 접근", tag: "구조체 · struct",
        summary: "struct 정의, 중첩 구조체, 값(.)과 포인터(->) 멤버 접근을 힙/스택에서 확인합니다.",
        file: "/tutorials/cpp/03_structs.cpp",
        code: String.raw`#include <iostream>

struct Vec2 {
    int x;
    int y;
};

struct Box2D {
    Vec2 origin;
    int width;
    int height;
};

void translate(Vec2* p, int dx, int dy) {
    p->x += dx;
    p->y += dy;
}

int main() {
    Box2D box{{2, 3}, 10, 5};
    translate(&box.origin, 4, 7);
    int area = box.width * box.height;
    std::cout << "(" << box.origin.x << "," << box.origin.y << ") area=" << area << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "구조체 중첩과 포인터 화살표(->)",
            text: "C++의 `struct`는 기본 접근 권한이 `public`인 데이터 묶음입니다. 포인터를 통해 구조체 필드를 읽고 쓸 때는 `(*p).x` 대신 `p->x`를 씁니다.",
            bubbles: [
              { at: "struct Box2D {", text: "`Vec2`를 멤버로 포함하는 중첩 구조체입니다." },
              { at: "p->x += dx;", text: "`->`는 포인터 역참조와 멤버 접근을 한 번에 수행합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "구조체 필드 변화 관찰",
            pane: "python",
            jump: (s) => s.event === "call" && s.func === "translate",
            text: "`translate(&box.origin, 4, 7)` 안에서 `p`가 `box.origin`의 주소를 가리키며 `x: 2→6`, `y: 3→10`으로 바뀝니다.",
            bubbles: [
              { target: "stack", text: "GDB가 구조체 각 필드의 값을 펼쳐서 보여 줍니다." },
            ],
            task: {
              prompt: "`area`가 `50`으로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("area") === 50 || "area = 50이 보이는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 박스 크기 바꾸기",
            text: "`Box2D`의 너비 `10`을 `12`로 바꾸어 넓이를 60으로 만드세요.",
            bubbles: [{ at: "Box2D box{{2, 3}, 10, 5};", text: "`10`을 `12`로 바꾸세요." }],
            task: {
              prompt: "출력이 `(6,10) area=60`이 되게 고치고 실행하세요.",
              check: freshOut("(6,10) area=60"),
              solution: ["Box2D box{{2, 3}, 10, 5};", "Box2D box{{2, 3}, 12, 5};"],
            },
          },
        ],
      },
      {
        id: "cpp-04-classes", title: "4. 클래스 · 캡슐화 · 불변식", tag: "클래스 · 캡슐화",
        summary: "private 필드, 생성자 초기화 리스트, const 메서드와 this 포인터를 추적합니다.",
        file: "/tutorials/cpp/04_classes.cpp",
        code: String.raw`#include <iostream>

class BoundedCounter {
private:
    int value_;
    int limit_;

public:
    BoundedCounter(int init, int limit) : value_(init), limit_(limit) {
        if (value_ > limit_) value_ = limit_;
    }

    void inc(int delta) {
        value_ = (value_ + delta > limit_) ? limit_ : (value_ + delta);
    }

    int value() const { return value_; }
};

int main() {
    BoundedCounter c(3, 10);
    c.inc(5);
    c.inc(6);
    std::cout << "val=" << c.value() << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "캡슐화와 불변식(invariant)",
            text: "`class`는 기본이 `private`입니다. `value_`를 외부에서 직접 바꾸지 못하게 막고 `inc()`를 통해서만 바꾸므로 `value_ <= limit_` 불변식이 항상 지켜집니다.",
            bubbles: [
              { at: "BoundedCounter(int init, int limit) : value_(init), limit_(limit)", text: "**멤버 초기화 리스트**로 생성과 동시에 필드를 초기화합니다." },
              { at: "int value() const", text: "`const` 메서드는 객체의 상태를 절대 수정하지 않겠다고 약속합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "this 포인터와 상한 클램핑",
            pane: "python",
            jump: (s) => s.event === "call" && /inc/.test(s.func || ""),
            text: "첫 번째 `c.inc(5)`에서는 `3 + 5 = 8`이 되고, 두 번째 `c.inc(6)`에서는 14가 상한 10을 넘으므로 `limit_`(10)으로 제한됩니다.",
            bubbles: [
              { target: "stack", text: "메서드 프레임의 `this` 포인터를 통해 `value_`와 `limit_`를 확인하세요." },
            ],
            task: {
              prompt: "객체 `c`의 `value_`가 `8`이 된 순간을 찾으세요.",
              check: (c) => c.field("c", "value_") === 8 || c.field("this", "value_") === 8 || "value_가 8이 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 상한(limit) 바꾸기",
            text: "상한 `10`을 `15`로 바꾸면 `3 + 5 + 6 = 14`가 그대로 유지됩니다.",
            bubbles: [{ at: "BoundedCounter c(3, 10);", text: "`10`을 `15`로 바꾸어 보세요." }],
            task: {
              prompt: "상한을 `15`로 고쳐 출력이 `val=14`가 되게 하세요.",
              check: freshOut("val=14"),
              solution: ["BoundedCounter c(3, 10);", "BoundedCounter c(3, 15);"],
            },
          },
        ],
      },
      {
        id: "cpp-05-stl", title: "5. STL 라이브러리와 헤더 분리", tag: "STL 라이브러리 · 2열",
        summary: "vector·map·algorithm(sort)·numeric(accumulate)과 사용자 헤더(.hpp)를 2열로 열어 추적합니다.",
        file: "/tutorials/cpp/05_stl.cpp",
        extraFiles: [
          {
            file: "/tutorials/cpp/score_utils.hpp",
            code: String.raw`#pragma once
#include <algorithm>
#include <numeric>
#include <vector>

inline int sum_top_k(std::vector<int> v, std::size_t k) {
    std::sort(v.begin(), v.end(), [](int a, int b) { return a > b; });
    if (k > v.size()) k = v.size();
    return std::accumulate(v.begin(), v.begin() + k, 0);
}
`,
          },
        ],
        columns: ["/tutorials/cpp/score_utils.hpp", "/tutorials/cpp/05_stl.cpp"],
        code: String.raw`#include <iostream>
#include <map>
#include <string>
#include <vector>
#include "score_utils.hpp"

int main() {
    std::vector<int> scores = {40, 95, 70, 85};
    std::map<std::string, int> meta;
    meta["count"] = static_cast<int>(scores.size());
    meta["top2"] = sum_top_k(scores, 2);
    std::cout << "count=" << meta["count"] << " top2=" << meta["top2"] << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "2열로 헤더와 소스 나란히 보기",
            text: "1열의 `score_utils.hpp`는 `<algorithm>`(`std::sort`)과 `<numeric>`(`std::accumulate`)을 조합한 함수이고, 2열의 `05_stl.cpp`는 `std::vector`·`std::map`으로 결과를 모읍니다.",
            bubbles: [
              { at: "std::sort(v.begin(), v.end()", file: "/tutorials/cpp/score_utils.hpp", text: "람다 비교자 `a > b`로 내림차순 정렬합니다." },
              { at: '#include "score_utils.hpp"', file: "/tutorials/cpp/05_stl.cpp", text: "같은 폴더의 사용자 헤더를 포함합니다." },
            ],
            task: { prompt: "`05_stl.cpp`를 실행하세요.", check: ran },
          },
          {
            title: "STL 컨테이너와 헤더 함수 추적",
            pane: "python", structMode: "structure",
            jump: (s) => s.func === "sum_top_k",
            text: "`sum_top_k`로 진입하면 `v`가 내림차순 `{95, 85, 70, 40}`으로 정렬되는 모습을 자료구조 상자에서 볼 수 있습니다.",
            bubbles: [
              { target: "structure", text: "`vector` 상자가 `{95, 85, 70, 40}`으로 정렬된 뒤 `map`에 결과가 저장됩니다." },
            ],
            task: {
              prompt: "`v`의 첫 번째 칸이 `95`가 된 단계까지 이동하세요.",
              check: (c) => c.items("v")?.[0] === 95 || "v가 내림차순 정렬되어 v[0] = 95인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 상위 3개 합계 구하기",
            text: "`sum_top_k(scores, 2)`의 인자를 `3`으로 바꾸어 `95 + 85 + 70 = 250`을 구하세요.",
            bubbles: [{ at: 'meta["top2"] = sum_top_k(scores, 2);', file: "/tutorials/cpp/05_stl.cpp", text: "`2`를 `3`으로 바꾸어 보세요." }],
            task: {
              prompt: "`k`를 `3`으로 바꿔 출력에 `top2=250`이 나오게 하세요.",
              check: freshOut("top2=250"),
              solution: ["sum_top_k(scores, 2)", "sum_top_k(scores, 3)"],
            },
          },
        ],
      },
      {
        id: "cpp-06-linked", title: "6. new / delete와 연결 리스트", tag: "힙 · 연결 리스트",
        summary: "힙에 동적 할당한 노드가 포인터로 연결되고 해제되는 과정을 봅니다.",
        file: "/tutorials/cpp/06_linked_list.cpp",
        code: String.raw`#include <iostream>

struct Node {
    int val;
    Node* next;
};

int main() {
    Node* head = nullptr;
    for (int v = 1; v <= 3; ++v) {
        head = new Node{v, head};
    }
    int sum = 0;
    for (Node* p = head; p != nullptr; p = p->next) {
        sum += p->val;
    }
    while (head != nullptr) {
        Node* nxt = head->next;
        delete head;
        head = nxt;
    }
    std::cout << "sum=" << sum << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "힙 노드 생성과 nullptr",
            text: "`new Node{v, head}`는 힙에 노드를 만들고 기존 `head`를 `next`로 이어 붙입니다. 사용이 끝난 뒤에는 `delete`로 메모리를 해제합니다.",
            bubbles: [
              { at: "head = new Node{v, head};", text: "앞에 끼워 넣기 때문에 3 → 2 → 1 → nullptr 순서가 됩니다." },
              { at: "delete head;", text: "다음 주소를 `nxt`에 먼저 챙겨 둔 뒤 현재 노드를 해제해야 안전합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "연결 사슬과 합산",
            pane: "python", structMode: "structure",
            jump: (s) => s.line === 14,
            text: "자료구조 그림에서 `head → 3 → 2 → 1` 화살표를 따라가며 `sum`이 누적되는 과정을 확인하세요.",
            bubbles: [{ target: "structure", text: "각 노드의 `next` 화살표가 다음 노드를 가리킵니다." }],
            task: {
              prompt: "`sum`이 `5`(3 + 2)가 된 순간을 찾으세요.",
              check: (c) => c.local("sum") === 5 || "sum = 5인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 노드 4개 합산",
            text: "반복 상한을 4로 늘려 `1 + 2 + 3 + 4 = 10`을 계산하세요.",
            bubbles: [{ at: "v <= 3", text: "`3`을 `4`로 바꾸세요." }],
            task: {
              prompt: "출력이 `sum=10`이 되게 수정하고 실행하세요.",
              check: freshOut("sum=10"),
              solution: ["v <= 3", "v <= 4"],
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 3. JAVA (변수·배열 · 메서드 · record 구조체 · 클래스·인터페이스 · 표준 라이브러리 · 재귀)
   * ====================================================================== */
  const java = {
    id: "java", label: "Java", icon: "☕", ext: "java",
    intro: "기본형·배열 · 메서드 호출 · record 구조체 · 클래스·인터페이스 · 컬렉션 라이브러리 · 재귀를 JDI 디버거로 추적합니다.",
    chapters: [
      {
        id: "java-01-variables", title: "1. 기본형 vs 참조형 · 배열", tag: "변수 · 배열",
        summary: "int/double 기본형 값 복사와 배열 참조 공유(aliasing)의 차이를 봅니다.",
        file: "/tutorials/java/variables/Main.java",
        code: String.raw`public class Main {
    public static void main(String[] args) {
        int a = 7;
        int b = a;
        b = 10;
        double avg = a / 2.0;

        int[] arr1 = {10, 20, 30};
        int[] arr2 = arr1;
        arr2[1] = 99;
        System.out.println("a=" + a + " avg=" + avg + " arr1[1]=" + arr1[1]);
    }
}
`,
        steps: [
          {
            title: "값 복사 vs 참조 복사",
            text: "기본형(`int`, `double`)은 값 자체가 복사되므로 `b = 10`을 해도 `a`는 그대로입니다. 반면 `arr2 = arr1`은 **같은 힙 배열 주소**를 공유합니다.",
            bubbles: [
              { at: "double avg = a / 2.0;", text: "`7 / 2`는 정수 나눗셈 `3`이지만 `2.0`으로 나누면 `3.5`가 됩니다." },
              { at: "arr2[1] = 99;", text: "`arr2`를 바꿨는데 같은 배열을 가리키는 `arr1[1]`도 함께 바뀝니다!" },
            ],
            task: { prompt: "코드를 실행하세요 (`javac -g` + JDI 추적).", check: ran },
          },
          {
            title: "자료구조 그림에서 별칭 확인",
            pane: "python", structMode: "structure",
            jump: (s) => s.line === 9,
            text: "자료구조 그림에서 `arr1`과 `arr2`가 **하나의 배열 상자**를 같이 가리키는 모습을 확인하세요.",
            bubbles: [{ target: "structure", text: "`arr1`과 `arr2` 두 화살표가 같은 배열 객체에 꽂힙니다." }],
            task: {
              prompt: "`arr1[1]`이 `99`로 바뀐 단계까지 이동하세요.",
              check: (c) => c.items("arr1")?.[1] === 99 || "arr1의 두 번째 칸이 99가 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 배열 첫 칸도 바꾸기",
            text: "`arr2[1] = 99;`를 `arr2[1] = 55;`로 바꾸어 `arr1[1]`도 55가 되는지 확인하세요.",
            bubbles: [{ at: "arr2[1] = 99;", text: "`99`를 `55`로 바꾸세요." }],
            task: {
              prompt: "출력이 `a=7 avg=3.5 arr1[1]=55`가 되게 하세요.",
              check: freshOut("a=7 avg=3.5 arr1[1]=55"),
              solution: ["arr2[1] = 99;", "arr2[1] = 55;"],
            },
          },
        ],
      },
      {
        id: "java-02-methods", title: "2. 메서드와 호출 스택", tag: "메서드 · 스코프",
        summary: "메서드 오버로딩과 매개변수 전달이 JDI 호출 스택에서 어떻게 동작하는지 봅니다.",
        file: "/tutorials/java/methods/Main.java",
        code: String.raw`public class Main {
    static int scale(int x, int factor) {
        return x * factor;
    }

    static void scaleInPlace(int[] xs, int factor) {
        for (int i = 0; i < xs.length; i++) {
            xs[i] = scale(xs[i], factor);
        }
    }

    public static void main(String[] args) {
        int[] nums = {2, 4, 6};
        scaleInPlace(nums, 3);
        System.out.println(nums[0] + "," + nums[1] + "," + nums[2]);
    }
}
`,
        steps: [
          {
            title: "메서드 간 호출 체인",
            text: "`main` → `scaleInPlace` → `scale` 순서로 호출 스택이 쌓입니다. `xs` 참조는 힙의 `nums` 배열을 그대로 가리킵니다.",
            bubbles: [
              { at: "static int scale(int x, int factor)", text: "반환값이 있는 메서드입니다." },
              { at: "xs[i] = scale(xs[i], factor);", text: "반복문 안에서 다른 메서드를 호출해 결과를 배열 칸에 덮어씁니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "반환값과 배열 갱신",
            pane: "python",
            jump: (s) => s.event === "call" && /scale/.test(s.func || ""),
            text: "`scale` 메서드가 반환될 때마다 JDI가 반환값(6, 12, 18)을 기록합니다.",
            bubbles: [{ target: "stack", text: "`main` · `scaleInPlace` · `scale` 세 프레임이 겹쳐 쌓이는 모습을 보세요." }],
            task: {
              prompt: "`nums[1]`이 `12`로 바뀐 단계까지 이동하세요.",
              check: (c) => c.items("nums")?.[1] === 12 || c.items("xs")?.[1] === 12 || "배열 두 번째 칸이 12가 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 배율 바꾸기",
            text: "배율 `3`을 `5`로 바꾸어 `{10, 20, 30}`을 만드세요.",
            bubbles: [{ at: "scaleInPlace(nums, 3);", text: "`3`을 `5`로 바꾸세요." }],
            task: {
              prompt: "출력이 `10,20,30`이 되게 하세요.",
              check: freshOut("10,20,30"),
              solution: ["scaleInPlace(nums, 3);", "scaleInPlace(nums, 5);"],
            },
          },
        ],
      },
      {
        id: "java-03-records", title: "3. 구조체 (Java 17 record)", tag: "구조체 · record",
        summary: "Java 17 record로 불변 데이터 구조체를 선언하고 힙 필드를 확인합니다.",
        file: "/tutorials/java/records/Main.java",
        code: String.raw`public class Main {
    record Rect(int width, int height) {
        Rect {
            if (width < 0 || height < 0) throw new IllegalArgumentException("negative");
        }
        int area() {
            return width * height;
        }
    }

    public static void main(String[] args) {
        Rect r1 = new Rect(4, 5);
        Rect r2 = new Rect(r1.width() + 2, r1.height());
        System.out.println("area1=" + r1.area() + " area2=" + r2.area());
    }
}
`,
        steps: [
          {
            title: "불변 데이터 구조체 record",
            text: "Java 17의 `record`는 필드, 생성자, 접근자(`width()`), `equals`, `toString`을 자동 생성하는 **불변 구조체**입니다.",
            bubbles: [
              { at: "record Rect(int width, int height)", text: "선언 한 줄로 `final` 필드를 가진 구조체가 정의됩니다." },
              { at: "Rect {", text: "컴팩트 생성자로 음수 너비·높이를 막는 검증을 넣을 수 있습니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "두 record 객체 비교",
            pane: "python",
            jump: (s) => s.line === 13,
            text: "불변이므로 `r1`을 수정하는 대신 새 값을 가진 `r2`를 만듭니다. 힙에서 두 객체 카드가 나란히 보입니다.",
            bubbles: [{ target: "heap", text: "`r1(4×5)`과 `r2(6×5)` 두 `Rect` 객체 카드를 비교하세요." }],
            task: {
              prompt: "`r2` 객체가 생성되어 `r2.width == 6`이 보이는 단계까지 이동하세요.",
              check: (c) => c.field("r2", "width") === 6 || "r2.width가 6인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 높이 늘리기",
            text: "`r2` 생성 시 높이를 `r1.height() + 3`으로 늘려 `area2=48`을 출력하세요.",
            bubbles: [{ at: "Rect r2 = new Rect(r1.width() + 2, r1.height());", text: "`r1.height()`를 `r1.height() + 3`으로 바꾸어 보세요." }],
            task: {
              prompt: "출력이 `area1=20 area2=48`이 되게 하세요.",
              check: freshOut("area1=20 area2=48"),
              solution: ["r1.height())", "r1.height() + 3)"],
            },
          },
        ],
      },
      {
        id: "java-04-classes", title: "4. 클래스 · 인터페이스 · 다형성", tag: "클래스 · 인터페이스",
        summary: "인터페이스 구현체 교체와 this 객체 필드 변화를 JDI로 추적합니다.",
        file: "/tutorials/java/classes/Main.java",
        code: String.raw`public class Main {
    interface Discount {
        int apply(int price);
    }

    static class FixedDiscount implements Discount {
        private final int off;
        FixedDiscount(int off) { this.off = off; }
        public int apply(int price) { return Math.max(0, price - off); }
    }

    static class Order {
        int total;
        void addItem(int price, Discount policy) {
            total += policy.apply(price);
        }
    }

    public static void main(String[] args) {
        Order order = new Order();
        Discount d = new FixedDiscount(500);
        order.addItem(3000, d);
        order.addItem(2000, d);
        System.out.println("total=" + order.total);
    }
}
`,
        steps: [
          {
            title: "인터페이스와 전략 주입",
            text: "`Order`는 구체적인 할인 방식 대신 `Discount` 인터페이스에만 의존합니다. `policy.apply(price)` 호출 시 실제 객체(`FixedDiscount`)의 메서드가 실행됩니다.",
            bubbles: [
              { at: "interface Discount", text: "할인 정책의 규약(계약)만 정의합니다." },
              { at: "total += policy.apply(price);", text: "런타임에 `d`의 실제 클래스 `FixedDiscount.apply`로 디스패치됩니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "힙 객체와 this 추적",
            pane: "python",
            jump: (s) => s.event === "call" && /addItem/.test(s.func || ""),
            text: "`addItem`이 두 번 호출되면서 `order.total`이 2500 → 4000으로 누적됩니다.",
            bubbles: [
              { target: "heap", text: "`Order`와 `FixedDiscount` 힙 카드를 확인하세요." },
              { target: "stack", text: "`this`와 `main`의 `order`가 같은 객체 ID를 가리킵니다." },
            ],
            task: {
              prompt: "`order.total`이 `4000`이 된 단계까지 이동하세요.",
              check: (c) => c.field("order", "total") === 4000 || c.field("this", "total") === 4000 || "order.total = 4000인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 할인 금액 바꾸기",
            text: "`FixedDiscount(500)`을 `FixedDiscount(1000)`으로 바꾸어 합계를 3000으로 만드세요.",
            bubbles: [{ at: "Discount d = new FixedDiscount(500);", text: "`500`을 `1000`으로 바꾸어 보세요." }],
            task: {
              prompt: "출력이 `total=3000`이 되게 하세요.",
              check: freshOut("total=3000"),
              solution: ["new FixedDiscount(500)", "new FixedDiscount(1000)"],
            },
          },
        ],
      },
      {
        id: "java-05-stdlib", title: "5. 표준 라이브러리 (ArrayList · HashMap)", tag: "표준 라이브러리",
        summary: "java.util 컬렉션으로 단어 빈도와 등장 순서를 추적합니다.",
        file: "/tutorials/java/stdlib/Main.java",
        code: String.raw`import java.util.*;

public class Main {
    public static void main(String[] args) {
        String[] words = {"cat", "dog", "cat", "bird", "dog", "cat"};
        Map<String, Integer> counts = new HashMap<>();
        List<String> order = new ArrayList<>();
        for (String w : words) {
            if (!counts.containsKey(w)) {
                order.add(w);
            }
            counts.put(w, counts.getOrDefault(w, 0) + 1);
        }
        System.out.println(order + " " + counts.get("cat"));
    }
}
`,
        steps: [
          {
            title: "ArrayList와 HashMap",
            text: "`ArrayList`는 순서대로 쌓는 목록, `HashMap`은 **키 → 값** 표입니다.",
            bubbles: [
              { at: "Map<String, Integer> counts", text: "단어마다 등장 횟수를 기록합니다." },
              { at: "List<String> order", text: "처음 본 단어를 순서대로 기록합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "맵과 리스트 성장 보기",
            pane: "python", structMode: "structure",
            jump: (s) => s.line === 12,
            text: "자료구조 그림에서 `counts`는 키-값 표로, `order`는 칸이 늘어나는 배열로 그려집니다.",
            bubbles: [{ target: "structure", text: "같은 키에 `put`하면 칸이 늘지 않고 값만 갱신됩니다." }],
            task: {
              prompt: "`counts`에 키가 3개(`cat`, `dog`, `bird`) 생긴 순간을 찾으세요.",
              check: (c) => c.len("counts") === 3 || "counts 맵 크기가 3이 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 다른 키 조회하기",
            text: "`counts.get(\"cat\")`을 `counts.get(\"dog\")`로 바꾸세요.",
            bubbles: [{ at: 'counts.get("cat")', text: "`\"dog\"` 빈도를 출력해 보세요." }],
            task: {
              prompt: "출력이 `[cat, dog, bird] 2`가 되게 하세요.",
              check: freshOut("[cat, dog, bird] 2"),
              solution: ['counts.get("cat")', 'counts.get("dog")'],
            },
          },
        ],
      },
      {
        id: "java-06-recursion", title: "6. 재귀 이진 탐색", tag: "재귀 · 이진 탐색",
        summary: "정렬된 배열에서 탐색 범위 [lo, hi]가 절반씩 줄어드는 재귀 호출을 추적합니다.",
        file: "/tutorials/java/search/Main.java",
        code: String.raw`public class Main {
    static int search(int[] arr, int target, int lo, int hi) {
        if (lo > hi) return -1;
        int mid = (lo + hi) / 2;
        if (arr[mid] == target) return mid;
        if (arr[mid] < target) return search(arr, target, mid + 1, hi);
        return search(arr, target, lo, mid - 1);
    }

    public static void main(String[] args) {
        int[] arr = {2, 5, 8, 12, 16, 23, 38};
        int idx = search(arr, 23, 0, arr.length - 1);
        System.out.println("index=" + idx);
    }
}
`,
        steps: [
          {
            title: "반씩 버리는 분할 정복",
            text: "가운데 인덱스 `mid`와 비교해 찾는 값이 있을 수 없는 절반을 버립니다.",
            bubbles: [
              { at: "int mid = (lo + hi) / 2;", text: "현재 구간 `[lo, hi]`의 가운데입니다." },
              { at: "if (arr[mid] < target)", text: "가운데 값이 작으면 오른쪽 절반 `[mid + 1, hi]`만 탐색합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "범위가 좁아지는 스택 프레임",
            pane: "python",
            jump: (s) => s.event === "call" && /search/.test(s.func || ""),
            text: "재귀 호출마다 `lo`, `hi` 구간이 절반으로 줄어듭니다.",
            bubbles: [{ target: "var:mid", text: "`mid`가 `5`(`arr[5] == 23`)가 되는 순간을 찾으세요." }],
            task: {
              prompt: "`mid == 5`인 단계까지 이동하세요.",
              check: (c) => c.local("mid") === 5 || "mid가 5가 되는 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 첫 번째 원소 찾기",
            text: "찾는 값을 `2`로 바꾸어 `index=0`을 확인하세요.",
            bubbles: [{ at: "search(arr, 23,", text: "`23`을 `2`로 바꾸세요." }],
            task: {
              prompt: "출력이 `index=0`이 되게 하세요.",
              check: freshOut("index=0"),
              solution: ["search(arr, 23,", "search(arr, 2,"],
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 4. RUST (변수·소유권 · 함수·빌림 · 구조체·enum · impl·trait · 표준라이브러리 2열 · 스마트포인터)
   * ====================================================================== */
  const rust = {
    id: "rust", label: "Rust", icon: "🦀", ext: "rs",
    intro: "변수·소유권 · 빌림(&/&mut) · struct/enum · impl/trait · std 라이브러리(2열) · Option<Box<T>>를 rustc + GDB로 배웁니다.",
    chapters: [
      {
        id: "rust-01-variables", title: "1. 변수 · mut · 소유권 이동", tag: "변수 · 소유권",
        summary: "불변 바인딩, 가변 mut, 섀도잉, Copy vs 소유권 이동(move)을 추적합니다.",
        file: "/tutorials/rust/01_variables.rs",
        code: String.raw`fn main() {
    let base = 10;
    let base = base + 5; // 섀도잉: 새 변수로 가림
    let mut bonus = 2;
    bonus += 3;

    let label = String::from("score");
    let moved_label = label; // 힙 문자열 소유권 이동
    let total = base + bonus;
    println!("{}={}", moved_label, total);
}
`,
        steps: [
          {
            title: "불변 기본값, 섀도잉, 이동",
            text: "Rust의 `let`은 기본적으로 불변입니다. 값을 바꾸려면 `let mut`를 쓰고, 같은 이름으로 다시 `let`하면 **섀도잉**이 됩니다. `String`은 대입 시 복사 대신 소유권이 **이동(move)**합니다.",
            bubbles: [
              { at: "let base = base + 5;", text: "기존 `base`를 읽은 뒤 새 `base`(15)를 만듭니다." },
              { at: "let moved_label = label;", text: "이후에는 `moved_label`만 문자열의 유일한 소유자입니다." },
            ],
            task: { prompt: "코드를 실행하세요 (`rustc -g` + GDB 추적).", check: ran },
          },
          {
            title: "스택 변수 변화 따라가기",
            pane: "python",
            jump: (s) => s.line === 5,
            text: "`bonus`가 `2 → 5`로 바뀌고, `total`이 `15 + 5 = 20`으로 계산되는 과정을 확인하세요.",
            bubbles: [{ target: "stack", text: "지역 변수의 값 변화를 단계별로 확인합니다." }],
            task: {
              prompt: "`total`이 `20`으로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("total") === 20 || "total = 20인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 가변 변수 값 변경",
            text: "`bonus += 3;`을 `bonus += 10;`으로 바꾸어 `score=27`이 출력되게 하세요.",
            bubbles: [{ at: "bonus += 3;", text: "`3`을 `10`으로 바꾸세요." }],
            task: {
              prompt: "출력이 `score=27`이 되게 하세요.",
              check: freshOut("score=27"),
              solution: ["bonus += 3;", "bonus += 10;"],
            },
          },
        ],
      },
      {
        id: "rust-02-functions", title: "2. 함수와 빌림 (& vs &mut)", tag: "함수 · 빌림",
        summary: "소유권을 넘기지 않고 읽는 불변 빌림(&)과 제자리에서 고치는 가변 빌림(&mut)을 봅니다.",
        file: "/tutorials/rust/02_functions.rs",
        code: String.raw`fn sum_slice(nums: &[i32]) -> i32 {
    let mut acc = 0;
    for x in nums {
        acc += *x;
    }
    acc
}

fn add_boost(nums: &mut Vec<i32>, delta: i32) {
    for x in nums.iter_mut() {
        *x += delta;
    }
}

fn main() {
    let mut scores = vec![10, 20, 30];
    let before = sum_slice(&scores);
    add_boost(&mut scores, 5);
    let after = sum_slice(&scores);
    println!("before={} after={}", before, after);
}
`,
        steps: [
          {
            title: "표현식 반환과 두 가지 빌림",
            text: "Rust 함수는 마지막 줄에 세미콜론이 없으면 그 값이 바로 반환됩니다. `&[i32]`는 읽기 전용 슬라이스 대여, `&mut Vec<i32>`는 수정 가능한 대여입니다.",
            bubbles: [
              { at: "fn sum_slice(nums: &[i32]) -> i32", text: "소유권을 가져가지 않으므로 호출 뒤에도 `scores`를 계속 쓸 수 있습니다." },
              { at: "add_boost(&mut scores, 5);", text: "가변 대여로 벡터 안의 원소들을 제자리에서 +5 합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "제자리 수정 확인하기",
            pane: "python", structMode: "structure",
            jump: (s) => s.func === "add_boost",
            text: "`add_boost`를 거치면 `scores` 벡터가 `{10, 20, 30}` → `{15, 25, 35}`로 바뀝니다.",
            bubbles: [{ target: "structure", text: "`scores`의 각 칸이 5씩 늘어나는 모습을 확인하세요." }],
            task: {
              prompt: "`after`가 `75`로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("after") === 75 || "after = 75인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 보너스 크기 바꾸기",
            text: "`add_boost(&mut scores, 5)`의 `5`를 `10`으로 바꾸어 `after=90`을 만드세요.",
            bubbles: [{ at: "add_boost(&mut scores, 5);", text: "`5`를 `10`으로 바꾸어 보세요." }],
            task: {
              prompt: "출력이 `before=60 after=90`이 되게 하세요.",
              check: freshOut("before=60 after=90"),
              solution: ["add_boost(&mut scores, 5);", "add_boost(&mut scores, 10);"],
            },
          },
        ],
      },
      {
        id: "rust-03-structs", title: "3. 구조체(struct) · 열거형(enum) · match", tag: "구조체 · enum",
        summary: "데이터를 묶는 struct와 합타입(algebraic data type) enum, 완전한 match 분기를 봅니다.",
        file: "/tutorials/rust/03_structs.rs",
        code: String.raw`struct Rect {
    w: i32,
    h: i32,
}

enum Shape {
    Square(i32),
    Box(Rect),
}

fn area(s: &Shape) -> i32 {
    match s {
        Shape::Square(side) => side * side,
        Shape::Box(r) => r.w * r.h,
    }
}

fn main() {
    let a = Shape::Square(5);
    let b = Shape::Box(Rect { w: 4, h: 6 });
    let total = area(&a) + area(&b);
    println!("total={}", total);
}
`,
        steps: [
          {
            title: "struct와 대수적 enum",
            text: "Rust의 `enum`은 각 변형(variant)이 서로 다른 데이터를 품을 수 있습니다. `match`는 모든 변형을 빠짐없이 처리해야 컴파일됩니다.",
            bubbles: [
              { at: "enum Shape {", text: "`Square(i32)`이거나 `Box(Rect)`인 합타입입니다." },
              { at: "match s {", text: "패턴 매칭으로 안의 `side` 또는 `Rect`를 안전하게 꺼냅니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "match 분기 추적하기",
            pane: "python",
            jump: (s) => s.func === "area",
            text: "`area(&a)`는 `Square(5)` 분기(25)로, `area(&b)`는 `Box(Rect{4, 6})` 분기(24)로 들어갑니다.",
            bubbles: [{ target: "stack", text: "GDB가 Rust `enum` 변형과 내부 `Rect` 필드를 표시합니다." }],
            task: {
              prompt: "`total`이 `49`로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("total") === 49 || "total = 49인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 정사각형 변 길이 바꾸기",
            text: "`Shape::Square(5)`를 `Shape::Square(6)`으로 바꾸어 `total=60`을 만드세요.",
            bubbles: [{ at: "let a = Shape::Square(5);", text: "`5`를 `6`으로 바꾸세요." }],
            task: {
              prompt: "출력이 `total=60`이 되게 하세요.",
              check: freshOut("total=60"),
              solution: ["Shape::Square(5)", "Shape::Square(6)"],
            },
          },
        ],
      },
      {
        id: "rust-04-traits", title: "4. impl 메서드와 trait 다형성", tag: "impl · trait",
        summary: "구조체에 메서드를 붙이는 impl과 인터페이스 역할을 하는 trait을 추적합니다.",
        file: "/tutorials/rust/04_traits.rs",
        code: String.raw`trait Measurable {
    fn score(&self) -> i32;
}

struct Task {
    weight: i32,
    done: bool,
}

impl Task {
    fn new(weight: i32) -> Self {
        Task { weight, done: false }
    }
    fn complete(&mut self) {
        self.done = true;
    }
}

impl Measurable for Task {
    fn score(&self) -> i32 {
        if self.done { self.weight } else { 0 }
    }
}

fn sum_scores<T: Measurable>(items: &[T]) -> i32 {
    let mut total = 0;
    for item in items {
        total += item.score();
    }
    total
}

fn main() {
    let mut t1 = Task::new(30);
    let t2 = Task::new(20);
    t1.complete();
    let list = vec![t1, t2];
    let s = sum_scores(&list);
    println!("score={}", s);
}
`,
        steps: [
          {
            title: "데이터(struct)와 동작(impl · trait)의 분리",
            text: "Rust에는 `class` 대신 `struct`로 데이터를, `impl`로 고유 메서드를, `trait`으로 공통 인터페이스를 정의합니다.",
            bubbles: [
              { at: "trait Measurable {", text: "`score(&self) -> i32` 규약을 선언합니다." },
              { at: "fn complete(&mut self)", text: "`&mut self`는 자기 자신의 필드를 바꾸는 메서드입니다." },
              { at: "fn sum_scores<T: Measurable>", text: "`Measurable`을 구현한 어떤 타입이든 받을 수 있는 제네릭 함수입니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "제네릭 함수와 메서드 호출",
            pane: "python",
            jump: (s) => s.func === "complete",
            text: "`t1.complete()`에서 `t1.done`이 `false → true`로 바뀌고, `sum_scores`는 완료된 `t1`의 30만 더합니다.",
            bubbles: [{ target: "stack", text: "`complete` 프레임에서 `self.done`이 바뀌는 순간을 확인하세요." }],
            task: {
              prompt: "`s`가 `30`으로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("s") === 30 || "s = 30인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 두 번째 작업도 완료하기",
            text: "`let t2`를 `let mut t2`로 바꾸고 `t2.complete();`를 호출해 합계를 50으로 만드세요.",
            bubbles: [{ at: "let t2 = Task::new(20);", text: "`mut`를 붙이고 아래에서 `t2.complete();`를 호출해 보세요." }],
            task: {
              prompt: "`t2`도 완료 처리해 출력이 `score=50`이 되게 하세요.",
              check: freshOut("score=50"),
              solution: ["    let t2 = Task::new(20);\n    t1.complete();", "    let mut t2 = Task::new(20);\n    t1.complete();\n    t2.complete();"],
            },
          },
        ],
      },
      {
        id: "rust-05-stdlib", title: "5. std 라이브러리와 모듈 분리", tag: "표준 라이브러리 · 2열",
        summary: "HashMap·VecDeque·이터레이터 체인과 별도 mod 파일을 2열로 열어 함께 추적합니다.",
        file: "/tutorials/rust/05_stdlib.rs",
        extraFiles: [
          {
            file: "/tutorials/rust/stats_mod.rs",
            code: String.raw`use std::collections::HashMap;

pub fn word_freq<'a>(words: &[&'a str]) -> HashMap<&'a str, usize> {
    let mut map = HashMap::new();
    for &w in words {
        *map.entry(w).or_insert(0) += 1;
    }
    map
}

pub fn sum_even(nums: &[i32]) -> i32 {
    nums.iter().copied().filter(|x| x % 2 == 0).sum()
}
`,
          },
        ],
        columns: ["/tutorials/rust/stats_mod.rs", "/tutorials/rust/05_stdlib.rs"],
        code: String.raw`mod stats_mod;

use std::collections::VecDeque;

fn main() {
    let words = vec!["rust", "lean", "rust", "cat"];
    let counts = stats_mod::word_freq(&words);
    let mut q = VecDeque::from(vec![2, 5, 8, 11, 14]);
    let _ = q.pop_front();
    let v: Vec<i32> = q.into_iter().collect();
    let even_sum = stats_mod::sum_even(&v);
    println!("rust={} even_sum={}", counts.get("rust").copied().unwrap_or(0), even_sum);
}
`,
        steps: [
          {
            title: "2열로 모듈 파일 함께 보기",
            text: "1열의 `stats_mod.rs`는 `std::collections::HashMap`과 이터레이터 어댑터(`filter`, `sum`)를 제공하고, 2열의 `05_stdlib.rs`가 `mod stats_mod;`로 연결합니다.",
            bubbles: [
              { at: "mod stats_mod;", file: "/tutorials/rust/05_stdlib.rs", text: "같은 폴더의 `stats_mod.rs`를 모듈로 컴파일에 포함합니다." },
              { at: "*map.entry(w).or_insert(0) += 1;", file: "/tutorials/rust/stats_mod.rs", text: "Entry API로 키가 없으면 0을 넣고 바로 +1 합니다." },
            ],
            task: { prompt: "`05_stdlib.rs`를 실행하세요.", check: ran },
          },
          {
            title: "HashMap과 VecDeque 추적",
            pane: "python", structMode: "structure",
            jump: (s) => /word_freq/.test(s.func || ""),
            text: "`stats_mod::word_freq` 안에서 `HashMap`이 채워지고, `main`에서 `VecDeque`의 맨 앞 `2`가 빠져나간 뒤 짝수 합 `8 + 14 = 22`가 구해집니다.",
            bubbles: [{ target: "structure", text: "`counts`와 `q`의 구조 변화를 확인하세요." }],
            task: {
              prompt: "`even_sum`이 `22`로 계산된 단계까지 이동하세요.",
              check: (c) => c.local("even_sum") === 22 || "even_sum = 22인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 맨 앞 꺼내지 않고 짝수 합 구하기",
            text: "`let _ = q.pop_front();` 줄을 지우면 `2 + 8 + 14 = 24`가 됩니다.",
            bubbles: [{ at: "let _ = q.pop_front();", file: "/tutorials/rust/05_stdlib.rs", text: "이 줄을 주석 처리(`//`)하거나 지워 보세요." }],
            task: {
              prompt: "`pop_front`를 제거하고 실행해 `rust=2 even_sum=24`가 출력되게 하세요.",
              check: freshOut("rust=2 even_sum=24"),
              solution: ["    let _ = q.pop_front();\n", ""],
            },
          },
        ],
      },
      {
        id: "rust-06-stack", title: "6. Option<Box<T>> 연결 스택", tag: "스마트 포인터",
        summary: "take()로 노드를 떼어 내고 붙이는 연결 스택과 ? 연산자를 자료구조 그림으로 봅니다.",
        file: "/tutorials/rust/06_stack.rs",
        code: String.raw`struct Node {
    val: i32,
    next: Option<Box<Node>>,
}

struct Stack {
    head: Option<Box<Node>>,
    size: usize,
}

impl Stack {
    fn push(&mut self, val: i32) {
        let old = self.head.take();
        self.head = Some(Box::new(Node { val, next: old }));
        self.size += 1;
    }

    fn pop(&mut self) -> Option<i32> {
        let node = self.head.take()?;
        self.head = node.next;
        self.size -= 1;
        Some(node.val)
    }
}

fn main() {
    let mut s = Stack { head: None, size: 0 };
    s.push(1);
    s.push(2);
    s.push(3);
    let top = s.pop();
    println!("{:?} size={}", top, s.size);
}
`,
        steps: [
          {
            title: "Option::take()와 Box<Node>",
            text: "`take()`는 `Option` 안의 소유권을 꺼내고 자리에 `None`을 남깁니다. `Box::new`는 노드를 힙에 할당합니다.",
            bubbles: [
              { at: "let old = self.head.take();", text: "소유권을 안전하게 옮기는 Rust의 핵심 관용구입니다." },
              { at: "let node = self.head.take()?;", text: "스택이 비어 `None`이면 panic 없이 즉시 `None`을 반환합니다." },
            ],
            task: { prompt: "코드를 실행하세요.", check: ran },
          },
          {
            title: "힙 노드 사슬 확인",
            pane: "python", structMode: "structure",
            jump: (s) => s.func === "main" && s.line === 31,
            text: "push 세 번 직후 스택은 `3 → 2 → 1` 순서로 연결됩니다.",
            bubbles: [{ target: "structure", text: "`s.head`에서 출발하는 노드 사슬을 따라가 보세요." }],
            task: {
              prompt: "`s.size`가 `3`이 된 단계까지 이동하세요.",
              check: (c) => c.field("s", "size") === 3 || c.field("self", "size") === 3 || "s.size = 3인 단계까지 이동하세요.",
            },
          },
          {
            title: "실습: 한 번 더 pop하기",
            text: "`pop()`을 한 번 더 호출해 두 번째 값 `2`를 꺼내세요.",
            bubbles: [{ at: "let top = s.pop();", text: "앞에 `s.pop();` 한 줄을 추가하세요." }],
            task: {
              prompt: "출력이 `Some(2) size=1`이 되게 하세요.",
              check: freshOut("Some(2) size=1"),
              solution: ["    let top = s.pop();", "    s.pop();\n    let top = s.pop();"],
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 5. LEAN 4 (증명 전략 3종 + 유명 정리 4종: 가우스·칸토어·유클리드·√2 무리수성)
   * ====================================================================== */
  const lean = {
    id: "lean4", label: "Lean 4", icon: "⊢", ext: "lean",
    intro: "등식·치환(calc/rw), 전향·후향 추론, 분기·귀류법 전략을 익히고, 보조정리를 직접 증명해 가우스 급수·칸토어·유클리드·√2 무리수성을 완결합니다.",
    chapters: [
      {
        id: "lean-01-calc-rw", title: "1. 증명 전략 ①: 계산 · 치환 (rfl · rw · calc)", tag: "증명 전략 ①",
        summary: "정의적 같음(rfl), 방향성 있는 등식 치환(rw / rw [← ...]), 단계별 calc 체인 전략을 배웁니다.",
        file: "/tutorials/lean/Tutorial01CalcRw.lean",
        code: String.raw`-- 전략 ①: 계산(rfl), 등식 치환(rw), 다단계 계산 사슬(calc)
theorem ex_rfl (n : Nat) : n + 0 = n := by
  rfl

-- rw [h]는 좌→우 치환, rw [← h]는 우→좌 치환입니다.
theorem ex_rw_symm (a b c : Nat) (h1 : a = b) (h2 : c = b) : a = c := by
  rw [h1]
  rw [← h2]

-- calc는 중간 식을 명시해 가독성 높은 등식 체인을 씁니다.
theorem ex_calc (a b c : Nat) : a + (b + c) = (b + a) + c := by
  calc
    a + (b + c) = (a + b) + c := (Nat.add_assoc a b c).symm
    _ = (b + a) + c := by rw [Nat.add_comm a b]

-- [연습] 결합·교환법칙(Nat.add_assoc, Nat.add_comm)으로 (a + b) + c = (a + c) + b를 증명하세요.
theorem tut_add_rearrange (a b c : Nat) : (a + b) + c = (a + c) + b := by
  sorry
`,
        steps: [
          {
            title: "세 가지 등식 전략 비교",
            text: "`rfl`은 양변을 계산해 같으면 바로 닫습니다. `rw [h]`는 목표 안의 좌변을 우변으로 바꾸며, `calc`는 여러 치환을 한눈에 보이게 연결합니다.",
            bubbles: [
              { at: "rw [← h2]", text: "`←`를 붙이면 등식 `c = b`를 **거꾸로**(`b` → `c`) 치환합니다." },
              { at: "theorem ex_calc", text: "`_ = ... := by ...` 형태로 매 줄 목표가 어떻게 변하는지 적습니다." },
            ],
            task: { prompt: "파일을 실행해 `ex_rfl`, `ex_rw_symm`, `ex_calc`의 목표 변화를 보세요.", check: ran },
          },
          {
            title: "목표 치환식(redex → contractum) 읽기",
            pane: "lean",
            jump: (s) => /rw \[← h2\]/.test(s.code || ""),
            text: "오른쪽 **⊢ Lean 4 증명** 패널에서 `rw` 한 줄마다 식의 어느 부분(`redex`)이 무엇(`contractum`)으로 바뀌는지 확인하세요.",
            bubbles: [
              { target: "goals", text: "전술 전·후의 가정과 목표(⊢)가 표시됩니다." },
              { target: "lean-next", text: "단계를 넘기며 `calc` 각 줄의 변화를 살펴보세요." },
            ],
          },
          {
            title: "연습 문제: 덧셈 재배열 증명하기",
            pane: "lean",
            text: "`(a + b) + c`를 `Nat.add_assoc`으로 `a + (b + c)`로 묶고, `Nat.add_comm b c`로 뒤집은 뒤, `(Nat.add_assoc a c b).symm`으로 다시 묶으면 `(a + c) + b`가 됩니다.",
            bubbles: [{ at: "sorry", text: "`sorry`를 지우고 `rw` 또는 `calc` 증명으로 채우세요." }],
            task: {
              prompt: "`tut_add_rearrange`를 `sorry` 없이 증명하세요.",
              check: proved,
              hint: "`rw [Nat.add_assoc, Nat.add_comm b c, ← Nat.add_assoc]` 한 줄로도 해결됩니다!",
              solution: ["sorry", "rw [Nat.add_assoc, Nat.add_comm b c, ← Nat.add_assoc]"],
            },
          },
        ],
      },
      {
        id: "lean-02-strategies", title: "2. 증명 전략 ②: 후향 추론 vs 전향 추론", tag: "증명 전략 ②",
        summary: "목표에서 거꾸로 쪼개는 후향(intro/constructor/apply)과 가정을 쌓아 나가는 전향(have) 전략을 익힙니다.",
        file: "/tutorials/lean/Tutorial02Strategies.lean",
        code: String.raw`-- 전략 ②: 후향 추론(목표 분해) vs 전향 추론(have로 중간 사실 구축)

-- 1) 후향 추론 예: 목표(P ∧ Q → Q ∧ P)에서 거꾸로 분해
theorem ex_backward (P Q : Prop) : P ∧ Q → Q ∧ P := by
  intro hpq
  constructor
  · exact hpq.2
  · exact hpq.1

-- 2) 전향 추론 예: have로 중간 증거를 차례로 만든 뒤 결론 도출
theorem ex_forward (P Q R : Prop) (hp : P) (hpq : P → Q) (hqr : Q → R) : R := by
  have hq : Q := hpq hp
  have hr : R := hqr hq
  exact hr

-- [연습] 커링(Currying) 동치: (P ∧ Q → R) ↔ (P → Q → R)
-- 힌트: constructor로 ↔를 두 방향으로 나누고, 왼쪽은 ⟨hp, hq⟩, 오른쪽은 hpq.1, hpq.2를 쓰세요.
theorem tut_curry_iff (P Q R : Prop) : (P ∧ Q → R) ↔ (P → Q → R) := by
  sorry
`,
        steps: [
          {
            title: "후향(Backward) vs 전향(Forward)",
            text: "**후향 추론**은 `⊢ A ∧ B`나 `⊢ A → B` 같은 목표 형태를 보고 `constructor`, `intro`, `apply`로 쪼갭니다. **전향 추론**은 `have hq : Q := ...`처럼 이미 가진 가정에서 새 사실을 앞으로 쌓아 갑니다.",
            bubbles: [
              { at: "constructor", text: "목표 `Q ∧ P`를 `Q`와 `P` 두 하위 목표로 분해합니다(후향)." },
              { at: "have hq : Q := hpq hp", text: "가정 `hp`와 `hpq`를 결합해 중간 사실 `hq`를 만듭니다(전향)." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "증명 분기와 자연 연역 트리",
            pane: "lean",
            jump: (s) => /constructor/.test(s.code || ""),
            text: "오른쪽 패널에서 `constructor`가 목표를 2개로 나누는 순간과 자연 연역 트리(`→I`, `∧I`, `∧E`)를 확인하세요.",
            bubbles: [{ target: "goals", text: "상위 목록에는 가정(Context), 아래에는 남은 목표가 표시됩니다." }],
          },
          {
            title: "연습 문제: 커링 동치 증명하기",
            pane: "lean",
            text: "`(P ∧ Q → R) ↔ (P → Q → R)`는 논리학과 함수형 프로그래밍(인자 2개 함수 ↔ 쌍 인자 함수)의 핵심 동치입니다. `constructor`로 양방향(`→`, `←`)을 각각 증명하세요.",
            bubbles: [{ at: "sorry", text: "양방향 증명으로 채워 보세요." }],
            task: {
              prompt: "`tut_curry_iff`를 `sorry` 없이 증명하세요.",
              check: proved,
              hint: "첫 방향: `intro h hp hq; exact h ⟨hp, hq⟩` · 둘째 방향: `intro h hpq; exact h hpq.1 hpq.2`",
              solution: ["sorry", "constructor\n  · intro h hp hq\n    exact h ⟨hp, hq⟩\n  · intro h hpq\n    exact h hpq.1 hpq.2"],
            },
          },
        ],
      },
      {
        id: "lean-03-cases-contra", title: "3. 증명 전략 ③: 경우 나누기 & 귀류법", tag: "증명 전략 ③",
        summary: "cases/rcases로 ∨·∃를 분해하고, Classical.byContradiction으로 귀류법과 드 모르간 법칙을 증명합니다.",
        file: "/tutorials/lean/Tutorial03CasesContra.lean",
        code: String.raw`-- 전략 ③: 경우 나누기(cases/rcases)와 귀류법(Classical.byContradiction)

-- ∨ 가정은 cases로 두 경우로 나눕니다.
theorem ex_or_comm (P Q : Prop) : P ∨ Q → Q ∨ P := by
  intro h
  cases h with
  | inl hp => exact Or.inr hp
  | inr hq => exact Or.inl hq

-- [연습 1] 드 모르간 법칙: ¬(P ∨ Q) ↔ ¬P ∧ ¬Q
theorem tut_demorgan_or (P Q : Prop) : ¬(P ∨ Q) ↔ ¬P ∧ ¬Q := by
  sorry

-- [연습 2] 귀류법으로 대우(Contrapositive) 역방향 증명하기
-- 힌트: intro h hp; apply Classical.byContradiction; intro hnq; ...
theorem tut_contrapositive (P Q : Prop) : (¬Q → ¬P) → (P → Q) := by
  sorry
`,
        steps: [
          {
            title: "cases 분기와 귀류법(¬¬Q → Q)",
            text: "`P ∨ Q`는 `inl`/`inr` 두 경우로 나뉩니다. 반면 직관주의 논리만으로 풀리지 않는 `(¬Q → ¬P) → (P → Q)`는 `Classical.byContradiction`으로 `¬Q`를 가정하고 모순(`False`)을 끌어내야 합니다.",
            bubbles: [
              { at: "cases h with", text: "왼쪽(`inl`)과 오른쪽(`inr`) 두 갈래로 나눕니다." },
              { at: "theorem tut_demorgan_or", text: "`¬A`는 곧 `A → False`이므로 `intro`로 `A`를 가정해 모순을 이끌면 됩니다." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 드 모르간 법칙 증명",
            pane: "lean",
            text: "`¬(P ∨ Q) ↔ ¬P ∧ ¬Q`를 증명하세요. 먼저 `tut_demorgan_or`만 완성해 실행하면 Lean 커널이 이 정리를 검증 목록에 등록합니다.",
            bubbles: [{ at: ["sorry", 1], text: "첫 번째 `sorry`를 드 모르간 법칙 증명으로 바꾸세요." }],
            task: {
              prompt: "`tut_demorgan_or`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("tut_demorgan_or"),
              hint: "`constructor` 후 `¬(P ∨ Q)`에서 `¬P`는 `intro hp; exact h (Or.inl hp)`로 증명합니다.",
              solution: [
                "theorem tut_demorgan_or (P Q : Prop) : ¬(P ∨ Q) ↔ ¬P ∧ ¬Q := by\n  sorry",
                "theorem tut_demorgan_or (P Q : Prop) : ¬(P ∨ Q) ↔ ¬P ∧ ¬Q := by\n  constructor\n  · intro h\n    constructor\n    · intro hp; exact h (Or.inl hp)\n    · intro hq; exact h (Or.inr hq)\n  · intro h hpq\n    cases hpq with\n    | inl hp => exact h.1 hp\n    | inr hq => exact h.2 hq",
              ],
            },
          },
          {
            title: "연습 2: 귀류법으로 대우 역방향 증명",
            pane: "lean",
            text: "`apply Classical.byContradiction`을 쓰면 목표 `Q`가 `False`로 바뀌고, 문맥에 `hnq : ¬Q`를 들여올 수 있습니다.",
            bubbles: [{ at: "sorry", text: "귀류법 증명으로 채우고 실행하세요." }],
            task: {
              prompt: "파일 전체가 `sorry` 없이 검증되게 하세요.",
              check: proved,
              hint: "`intro h hp; apply Classical.byContradiction; intro hnq; exact (h hnq) hp`",
              solution: ["sorry", "intro h hp\n  apply Classical.byContradiction\n  intro hnq\n  exact (h hnq) hp"],
            },
          },
        ],
      },
      {
        id: "lean-04-gauss", title: "4. 유명 정리 ①: 가우스 등차급수 정리", tag: "유명 정리 ① 가우스",
        summary: "대수 보조정리 gauss_step을 먼저 증명한 뒤 귀납법으로 1+2+…+n = n(n+1)/2를 증명합니다.",
        file: "/tutorials/lean/Tutorial04GaussSum.lean",
        code: String.raw`-- 유명 정리 ①: 가우스의 등차급수 합 공식  2 * (0 + 1 + ... + n) = n * (n + 1)
-- 자연수 나눗셈(/)은 내림이 생기므로 양변에 2를 곱한 형태로 정식화하는 것이 핵심 전략입니다.

def sumTo : Nat → Nat
  | 0 => 0
  | n + 1 => sumTo n + (n + 1)

-- [연습 1: 보조정리] 귀납 단계의 대수 항등식을 먼저 증명하세요.
-- 힌트: (Nat.add_mul k 2 (k + 1)).symm 과 Nat.mul_comm 을 사용해 보세요.
theorem gauss_step (k : Nat) : k * (k + 1) + 2 * (k + 1) = (k + 1) * (k + 2) := by
  sorry

-- [연습 2: 본 정리] 수학적 귀납법으로 가우스 급수 정리를 완성하세요.
-- 힌트: induction n with | zero => rfl | succ k ih => unfold sumTo; rw [Nat.mul_add, ih]; exact gauss_step k
theorem gauss_formula (n : Nat) : 2 * sumTo n = n * (n + 1) := by
  sorry
`,
        steps: [
          {
            title: "나눗셈 회피 전략과 보조정리 분해",
            text: "자연수에서 `/`는 버림 나눗셈이라 대수 법칙이 까다롭습니다. 그래서 `sumTo n = n*(n+1)/2` 대신 `2 * sumTo n = n * (n + 1)`로 서술하고, 귀납 단계의 곱셈 정리는 **보조정리 `gauss_step`**으로 먼저 떼어 냅니다.",
            bubbles: [
              { at: "def sumTo : Nat → Nat", text: "0부터 n까지의 합을 재귀적으로 정의합니다." },
              { at: "theorem gauss_step", text: "귀납 단계에서 필요한 대수 정리입니다." },
            ],
            task: { prompt: "파일을 실행해 구조를 확인하세요.", check: ran },
          },
          {
            title: "연습 1: 보조정리 gauss_step 증명",
            pane: "lean",
            text: "`k * (k + 1) + 2 * (k + 1)`에서 공통인수 `(k + 1)`을 `Nat.add_mul`의 역방향으로 묶으면 `(k + 2) * (k + 1)`이 됩니다.",
            bubbles: [{ at: ["sorry", 1], text: "`gauss_step`의 `sorry`를 채우고 실행하세요." }],
            task: {
              prompt: "`gauss_step`이 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("gauss_step"),
              hint: "`have h1 : k * (k + 1) + 2 * (k + 1) = (k + 2) * (k + 1) := (Nat.add_mul k 2 (k + 1)).symm` 뒤 `rw [h1, Nat.mul_comm]`",
              solution: [
                "theorem gauss_step (k : Nat) : k * (k + 1) + 2 * (k + 1) = (k + 1) * (k + 2) := by\n  sorry",
                "theorem gauss_step (k : Nat) : k * (k + 1) + 2 * (k + 1) = (k + 1) * (k + 2) := by\n  have h1 : k * (k + 1) + 2 * (k + 1) = (k + 2) * (k + 1) := (Nat.add_mul k 2 (k + 1)).symm\n  rw [h1, Nat.mul_comm]",
              ],
            },
          },
          {
            title: "연습 2: 본 정리 gauss_formula 완성",
            pane: "lean",
            text: "이제 `induction n`으로 기저(`0`)와 귀납 단계(`succ k ih`)를 나누고, `ih`와 방금 증명한 `gauss_step k`를 결합해 **가우스 공식**을 완결하세요!",
            bubbles: [{ at: "sorry", text: "`gauss_formula`의 `sorry`를 귀납법 증명으로 채우세요." }],
            task: {
              prompt: "가우스 정리까지 모두 `sorry` 없이 검증되게 하세요.",
              check: proved,
              hint: "`unfold sumTo`로 `sumTo (k + 1)`을 펼친 뒤 `rw [Nat.mul_add, ih]` 하면 `gauss_step k`와 모양이 똑같아집니다.",
              solution: [
                "sorry",
                "induction n with\n  | zero => rfl\n  | succ k ih =>\n    unfold sumTo\n    rw [Nat.mul_add, ih]\n    exact gauss_step k",
              ],
            },
          },
        ],
      },
      {
        id: "lean-05-cantor", title: "5. 유명 정리 ②: 칸토어의 대각선 정리", tag: "유명 정리 ② 칸토어",
        summary: "러셀 역설 보조정리 ¬(P ↔ ¬P)를 먼저 증명한 뒤, f : A → (A → Prop)이 전사가 될 수 없음을 증명합니다.",
        file: "/tutorials/lean/Tutorial05Cantor.lean",
        code: String.raw`-- 유명 정리 ②: 칸토어의 정리 (어떤 집합 A에서도 A → (A → Prop) 전사 함수는 없다)
-- 대각선 집합 diag f := { x | x ∉ f x } 를 구성하면 어떤 a도 diag f와 같을 수 없습니다.

def diag {A : Type} (f : A → A → Prop) : A → Prop :=
  fun x => ¬ f x x

-- [연습 1: 보조정리] 자기 부정과 동치인 명제는 존재하지 않습니다 (러셀 역설의 핵심).
theorem no_iff_not (P : Prop) : ¬ (P ↔ ¬ P) := by
  sorry

-- [연습 2: 본 정리] 칸토어의 정리
-- 힌트: intro ⟨a, ha⟩ 후 have heq : f a a = ¬ f a a := congrFun ha a 로 대각 성분에서 모순을 끌어내세요.
theorem cantor_no_surjection {A : Type} (f : A → A → Prop) : ¬ ∃ a, f a = diag f := by
  sorry
`,
        steps: [
          {
            title: "대각선 구성(Diagonalization)",
            text: "`f : A → (A → Prop)`은 각 원소 `a`에 부분집합 `f a`를 대응시킵니다. 대각선 부분집합 `diag f`는 자기 자신을 포함하지 않는 원소들 `{ x | ¬ f x x }`입니다.",
            bubbles: [
              { at: "def diag", text: "`a`가 `diag f`에 속할 조건은 `¬ f a a`입니다." },
              { at: "theorem no_iff_not", text: "`P ↔ ¬P`가 모순임을 먼저 증명해 두면 칸토어 정리가 단 몇 줄로 풀립니다." },
            ],
            task: { prompt: "파일을 실행해 구조를 확인하세요.", check: ran },
          },
          {
            title: "연습 1: 보조정리 no_iff_not 증명",
            pane: "lean",
            text: "`h : P ↔ ¬P`에서 먼저 `have hnp : ¬P := fun hp => (h.mp hp) hp`를 만들고, `h.mpr hnp`로 `P`를 얻어 모순을 도출하세요.",
            bubbles: [{ at: ["sorry", 1], text: "`no_iff_not`을 완성하고 실행하세요." }],
            task: {
              prompt: "`no_iff_not`이 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("no_iff_not"),
              hint: "`intro h; have hnp : ¬ P := fun hp => (h.mp hp) hp; exact hnp (h.mpr hnp)`",
              solution: [
                "theorem no_iff_not (P : Prop) : ¬ (P ↔ ¬ P) := by\n  sorry",
                "theorem no_iff_not (P : Prop) : ¬ (P ↔ ¬ P) := by\n  intro h\n  have hnp : ¬ P := fun hp => (h.mp hp) hp\n  exact hnp (h.mpr hnp)",
              ],
            },
          },
          {
            title: "연습 2: 칸토어의 정리 완성",
            pane: "lean",
            text: "만약 `f a = diag f`인 `a`가 있다면 `congrFun ha a`로부터 `f a a = ¬ f a a`가 됩니다. 여기서 `f a a ↔ ¬ f a a`를 만들어 `no_iff_not`에 넘기세요!",
            bubbles: [{ at: "sorry", text: "`cantor_no_surjection`의 `sorry`를 채우세요." }],
            task: {
              prompt: "칸토어 정리까지 모두 `sorry` 없이 검증되게 하세요.",
              check: proved,
              hint: "`have heq : f a a = ¬ f a a := congrFun ha a`와 `⟨fun h => Eq.mp heq h, fun h => Eq.mpr heq h⟩`를 써 보세요.",
              solution: [
                "sorry",
                "intro ⟨a, ha⟩\n  have heq : f a a = ¬ f a a := congrFun ha a\n  have hiff : f a a ↔ ¬ f a a := ⟨fun h => Eq.mp heq h, fun h => Eq.mpr heq h⟩\n  exact no_iff_not (f a a) hiff",
              ],
            },
          },
        ],
      },
      {
        id: "lean-06-euclid", title: "6. 유명 정리 ③: 유클리드의 소수 무한성", tag: "유명 정리 ③ 유클리드",
        summary: "인접한 두 수의 공약수는 1뿐임을 먼저 증명하고, n! + 1의 소인수를 통해 모든 n보다 큰 소수가 존재함을 증명합니다.",
        file: "/tutorials/lean/Tutorial06EuclidPrimes.lean",
        code: String.raw`-- 유명 정리 ③: 유클리드의 소수 무한성 정리 (∀ n, ∃ p, n < p ∧ IsPrime p)
def Divides (d n : Nat) : Prop := ∃ k, n = d * k
def IsPrime (p : Nat) : Prop := 1 < p ∧ ∀ d, Divides d p → d = 1 ∨ d = p

def fact : Nat → Nat
  | 0 => 1
  | n + 1 => (n + 1) * fact n

theorem fact_pos (n : Nat) : 0 < fact n := by
  induction n with
  | zero => decide
  | succ k ih => unfold fact; exact Nat.mul_pos (Nat.succ_pos k) ih

theorem dvd_trans' {a b c : Nat} (h1 : Divides a b) (h2 : Divides b c) : Divides a c := by
  rcases h1 with ⟨k, rfl⟩; rcases h2 with ⟨m, rfl⟩
  exact ⟨k * m, Nat.mul_assoc a k m⟩

theorem dvd_fact {d n : Nat} (hd : 0 < d) (hdn : d ≤ n) : Divides d (fact n) := by
  induction n with
  | zero => omega
  | succ k ih =>
    unfold fact
    cases Nat.eq_or_lt_of_le hdn with
    | inl heq => subst heq; exact ⟨fact k, rfl⟩
    | inr hlt => exact dvd_trans' (ih (Nat.lt_succ_iff.mp hlt)) ⟨k + 1, Nat.mul_comm _ _⟩

theorem dvd_le {d n : Nat} (hn : 0 < n) (hd : Divides d n) : d ≤ n := by
  rcases hd with ⟨k, rfl⟩
  cases k with
  | zero => simp at hn
  | succ m =>
    have : d * 1 ≤ d * (m + 1) := Nat.mul_le_mul_left d (Nat.succ_pos m)
    omega

theorem exists_prime_factor (N : Nat) : 1 < N → ∃ p, IsPrime p ∧ Divides p N := by
  intro hN
  by_cases hp : IsPrime N
  · exact ⟨N, hp, ⟨1, (Nat.mul_one N).symm⟩⟩
  · have hcomp : ∃ d, Divides d N ∧ d ≠ 1 ∧ d ≠ N := by
      apply Classical.byContradiction
      intro hno; apply hp; constructor
      · exact hN
      · intro d hd
        by_cases h1 : d = 1; · exact Or.inl h1
        · by_cases h2 : d = N; · exact Or.inr h2
          · exact False.elim (hno ⟨d, hd, h1, h2⟩)
    rcases hcomp with ⟨d, hd, hd1, hdN⟩
    have hd_le : d ≤ N := dvd_le (by omega) hd
    have hd_pos : 0 < d := by
      rcases hd with ⟨k, rfl⟩
      cases d with | zero => simp at hN | succ m => exact Nat.succ_pos m
    have hd_gt1 : 1 < d := by omega
    rcases exists_prime_factor d hd_gt1 with ⟨p, hp_prime, hpd⟩
    exact ⟨p, hp_prime, dvd_trans' hpd hd⟩
termination_by N

-- [연습 1: 보조정리] d가 m과 m+1을 모두 나누면 d = 1 입니다.
theorem dvd_add_one_imp_one {d m : Nat} (h1 : Divides d m) (h2 : Divides d (m + 1)) : d = 1 := by
  sorry

-- [연습 2: 유클리드 정리] 어떤 수 n을 주어도 그보다 큰 소수 p가 존재합니다.
-- 전략: N = fact n + 1 의 소인수 p를 뽑고, p ≤ n 이라면 dvd_fact와 dvd_add_one_imp_one으로 모순을 내세요.
theorem euclid_infinitely_many_primes (n : Nat) : ∃ p, n < p ∧ IsPrime p := by
  sorry
`,
        steps: [
          {
            title: "유클리드 증명의 설계도",
            text: "`n!`을 나눌 수 있는 1보다 큰 수 `p ≤ n`은 `n! + 1`을 절대 나눌 수 없습니다(두 인접 정수의 공약수는 1뿐이기 때문입니다). 따라서 `n! + 1`의 소인수 `p`는 반드시 `n < p`여야 합니다.",
            bubbles: [
              { at: "theorem dvd_fact", text: "1 이상 n 이하의 모든 수 `d`는 `fact n`을 나눕니다." },
              { at: "theorem exists_prime_factor", text: "1보다 큰 모든 자연수는 적어도 하나의 소인수를 가집니다." },
            ],
            task: { prompt: "파일을 실행해 사전 보조정리들이 통과하는지 확인하세요.", check: ran },
          },
          {
            title: "연습 1: 인접 정수의 공약수 보조정리",
            pane: "lean",
            text: "`m = d * a`이고 `m + 1 = d * b`이면 `d * (b - a) = 1`이 되어 `d = 1`이어야 합니다. 먼저 `dvd_add_one_imp_one`을 증명하세요.",
            bubbles: [{ at: ["sorry", 1], text: "`dvd_add_one_imp_one`의 `sorry`를 채우고 실행하세요." }],
            task: {
              prompt: "`dvd_add_one_imp_one`이 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("dvd_add_one_imp_one"),
              hint: "`rcases h1 with ⟨a, rfl⟩; rcases h2 with ⟨b, hb⟩` 후 `Nat.mul_sub_left_distrib`로 `d * (b - a) = 1`을 만드세요.",
              solution: [
                "theorem dvd_add_one_imp_one {d m : Nat} (h1 : Divides d m) (h2 : Divides d (m + 1)) : d = 1 := by\n  sorry",
                "theorem dvd_add_one_imp_one {d m : Nat} (h1 : Divides d m) (h2 : Divides d (m + 1)) : d = 1 := by\n  rcases h1 with ⟨a, rfl⟩\n  rcases h2 with ⟨b, hb⟩\n  have hle : d * a < d * b := by omega\n  have hpos : 0 < d := by\n    cases d with | zero => simp at hle | succ k => exact Nat.succ_pos k\n  have hlt : a < b := (Nat.mul_lt_mul_left hpos).mp hle\n  have hdiff : d * (b - a) = 1 := by rw [Nat.mul_sub_left_distrib]; omega\n  cases d with\n  | zero => simp at hdiff\n  | succ k =>\n    cases k with\n    | zero => rfl\n    | succ k' =>\n      have hle2 : (k' + 2) * 1 ≤ (k' + 2) * (b - a) := Nat.mul_le_mul_left (k' + 2) (by omega)\n      rw [hdiff] at hle2; omega",
              ],
            },
          },
          {
            title: "연습 2: 유클리드 정리 완성",
            pane: "lean",
            text: "`exists_prime_factor (fact n + 1)`로 소인수 `p`를 꺼낸 뒤, `by_cases hle : p ≤ n`으로 분기해 `p ≤ n`이면 `dvd_fact` + `dvd_add_one_imp_one`로 `p = 1` 모순을 얻으세요!",
            bubbles: [{ at: "sorry", text: "유클리드 소수 무한성 정리를 완결하세요." }],
            task: {
              prompt: "`euclid_infinitely_many_primes`까지 `sorry` 없이 검증되게 하세요.",
              check: proved,
              hint: "`have hN : 1 < fact n + 1 := by have := fact_pos n; omega`로 시작해 `rcases exists_prime_factor (fact n + 1) hN with ⟨p, hp_prime, hp_dvd⟩`를 쓰세요.",
              solution: [
                "sorry",
                "have hN : 1 < fact n + 1 := by have := fact_pos n; omega\n  rcases exists_prime_factor (fact n + 1) hN with ⟨p, hp_prime, hp_dvd⟩\n  refine ⟨p, ?_, hp_prime⟩\n  by_cases hle : p ≤ n\n  · have hpos : 0 < p := by have := hp_prime.1; omega\n    have hp1 : p = 1 := dvd_add_one_imp_one (dvd_fact hpos hle) hp_dvd\n    have := hp_prime.1; omega\n  · omega",
              ],
            },
          },
        ],
      },
      {
        id: "lean-07-sqrt2", title: "7. 유명 정리 ④: √2의 무리수성 (무한 강하법)", tag: "유명 정리 ④ √2 무리수",
        summary: "홀짝성 보조정리와 강하 등식을 증명한 뒤, b에 대한 무한 강하법으로 a² ≠ 2b²을 증명합니다.",
        file: "/tutorials/lean/Tutorial07Sqrt2.lean",
        code: String.raw`-- 유명 정리 ④: √2의 무리수성 (b > 0 이면 a * a ≠ 2 * (b * b))
-- 피타고라스 학파의 무한 강하법(Infinite Descent)을 Lean 4로 형식화합니다.

theorem even_or_odd (n : Nat) : (∃ k, n = 2 * k) ∨ (∃ k, n = 2 * k + 1) := by
  by_cases h : n % 2 = 0
  · exact Or.inl ⟨n / 2, by omega⟩
  · exact Or.inr ⟨n / 2, by omega⟩

theorem two_mul_sq (k : Nat) : (2 * k) * (2 * k) = 2 * (2 * (k * k)) := by
  calc
    (2 * k) * (2 * k) = 2 * (k * (2 * k)) := Nat.mul_assoc 2 k (2 * k)
    _ = 2 * ((2 * k) * k) := by rw [Nat.mul_comm k (2 * k)]
    _ = 2 * (2 * (k * k)) := by rw [Nat.mul_assoc 2 k k]

-- [연습 1: 홀짝 보조정리] a²이 짝수이면 a도 짝수입니다.
-- 힌트: cases even_or_odd a 로 나누어 홀수 (2*k+1)² 은 홀수임을 보이면 모순!
theorem even_of_sq_even (a m : Nat) (h : a * a = 2 * m) : ∃ k, a = 2 * k := by
  sorry

-- [연습 2: 강하 등식] (2k)² = 2b² 이면 b² = 2k² 입니다.
theorem descent_eq (k b : Nat) (h : (2 * k) * (2 * k) = 2 * (b * b)) : b * b = 2 * (k * k) := by
  sorry

-- [연습 3: 본 정리] 무한 강하법으로 √2의 무리수성 완성
-- 전략: a = 2k, b = 2b' 로 내려가면 b' < b 이고 0 < b' 이므로 더 작은 해 (k, b')에 재귀 호출!
theorem sqrt2_irrational : ∀ b, 0 < b → ∀ a, a * a ≠ 2 * (b * b) := by
  sorry
`,
        steps: [
          {
            title: "무한 강하법 전략",
            text: "`a² = 2b²` (b > 0)인 해가 있다면 ① `a = 2k` 짝수이고, ② `b² = 2k²`가 되며, ③ 따라서 `b = 2b'`도 짝수가 되어 더 작은 분모 `b' < b`에 대해 `k² = 2b'²`이 성립합니다. 자연수는 0 밑으로 무한히 작아질 수 없으므로 모순입니다!",
            bubbles: [
              { at: "theorem two_mul_sq", text: "`(2k)² = 4k² = 2·(2k²)`를 미리 분리해 두었습니다." },
              { at: "theorem sqrt2_irrational", text: "Lean 4의 정초 재귀(`termination_by b => b`)가 곧 수학적 무한 강하법입니다." },
            ],
            task: { prompt: "파일을 실행해 초기 보조정리를 확인하세요.", check: ran },
          },
          {
            title: "연습 1: 제곱이 짝수면 원래 수도 짝수",
            pane: "lean",
            text: "`cases even_or_odd a`에서 홀수 경우 `(2*k+1)*(2*k+1) = 2*(2*(k*k)+2*k) + 1`을 전개해 `2*m`과 모순됨을 보이세요.",
            bubbles: [{ at: ["sorry", 1], text: "`even_of_sq_even`을 증명하고 실행하세요." }],
            task: {
              prompt: "`even_of_sq_even`이 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("even_of_sq_even"),
              hint: "`rw [Nat.add_mul, Nat.mul_add, Nat.mul_add, two_mul_sq k]` 뒤 `omega`를 쓰세요.",
              solution: [
                "theorem even_of_sq_even (a m : Nat) (h : a * a = 2 * m) : ∃ k, a = 2 * k := by\n  sorry",
                "theorem even_of_sq_even (a m : Nat) (h : a * a = 2 * m) : ∃ k, a = 2 * k := by\n  cases even_or_odd a with\n  | inl heven => exact heven\n  | inr hodd =>\n    rcases hodd with ⟨k, rfl⟩\n    have hmul : (2 * k + 1) * (2 * k + 1) = 2 * (2 * (k * k) + 2 * k) + 1 := by\n      rw [Nat.add_mul, Nat.mul_add, Nat.mul_add, two_mul_sq k]; omega\n    rw [hmul] at h; omega",
              ],
            },
          },
          {
            title: "연습 2: 강하 등식 descent_eq",
            pane: "lean",
            text: "`two_mul_sq k`로 좌변을 `2 * (2 * (k * k))`로 바꾼 뒤 `omega`로 양변 2를 약분하세요.",
            bubbles: [{ at: ["sorry", 1], text: "`descent_eq`를 증명하고 실행하세요." }],
            task: {
              prompt: "`descent_eq`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("descent_eq"),
              solution: [
                "theorem descent_eq (k b : Nat) (h : (2 * k) * (2 * k) = 2 * (b * b)) : b * b = 2 * (k * k) := by\n  sorry",
                "theorem descent_eq (k b : Nat) (h : (2 * k) * (2 * k) = 2 * (b * b)) : b * b = 2 * (k * k) := by\n  rw [two_mul_sq k] at h; omega",
              ],
            },
          },
          {
            title: "연습 3: √2 무리수성 완성",
            pane: "lean",
            text: "이제 `even_of_sq_even`을 두 번, `descent_eq`를 두 번 써서 `b' < b`인 재귀 호출 `sqrt2_irrational b' hb'_pos k ...`로 모순을 닫으세요!",
            bubbles: [{ at: "sorry", text: "무한 강하법 본 증명을 채우세요." }],
            task: {
              prompt: "`sqrt2_irrational`까지 `sorry` 없이 검증되게 하세요.",
              check: proved,
              solution: [
                "  sorry\n",
                "  intro b hb a ha\n  rcases even_of_sq_even a (b * b) ha with ⟨k, rfl⟩\n  have hbb : b * b = 2 * (k * k) := descent_eq k b ha\n  rcases even_of_sq_even b (k * k) hbb with ⟨b', hb'⟩\n  have hb'_pos : 0 < b' := by omega\n  have hb'_lt : b' < b := by omega\n  rw [hb'] at hbb\n  exact sqrt2_irrational b' hb'_pos k (descent_eq b' k hbb)\ntermination_by b => b\n",
              ],
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 6. CATEGORY THEORY (증명 전략 3종 + 유명 정리 4종: 고드망·수반Hom·모나드·요네다 2열)
   * ====================================================================== */
  const category = {
    id: "category", label: "Category", icon: "𝒞", ext: "cat",
    intro: "도식 추적 · 역원 · 보편성(β/η) 증명 전략과 고드망 교환법칙 · 수반 Hom-전단사 · 모나드 유도(Huber) · 요네다 보조정리를 직접 증명합니다.",
    chapters: [
      {
        id: "cat-01-pasting", title: "1. 증명 전략 ①: 도식 추적과 사각형 붙여넣기", tag: "증명 전략 ①",
        summary: "항등(simp_id)·결합법칙(assoc)과 가환 사각형의 수평 붙여넣기(Pasting Lemma)를 증명합니다.",
        file: "/tutorials/category/01_pasting.cat",
        code: String.raw`-- 전략 ①: 사상 합성, 결합법칙, 가환 사각형 붙여넣기(Pasting)
category C
object A, B, X, A', B', X' : C
morphism f : A -> B
morphism g : B -> X
morphism f' : A' -> B'
morphism g' : B' -> X'
morphism u : A -> A'
morphism v : B -> B'
morphism w : X -> X'

axiom sq1 : v ∘ f = f' ∘ u
axiom sq2 : w ∘ g = g' ∘ v

-- 전략 예시: 항등 사상 제거
theorem tut_unit_ex : id(B) ∘ f ∘ id(A) = f by
  simp_id
  rfl

-- [연습 1: 보조정리] 왼쪽 사각형을 먼저 통과하고 w를 붙입니다.
lemma paste_step : w ∘ (g ∘ f) = (w ∘ g) ∘ f by
  assoc
  rfl

-- [연습 2: 붙여넣기 정리] sq1과 sq2가 가환하면 바깥 큰 직사각형도 가환합니다!
-- 힌트: rw [paste_step] 또는 assoc -> rw [sq2] -> assoc -> rw [sq1] -> rfl
theorem outer_rectangle : w ∘ (g ∘ f) = (g' ∘ f') ∘ u by
  rfl
`,
        steps: [
          {
            title: "도식 추적이란?",
            text: "두 개의 가환 사각형 `sq1`과 `sq2`를 나란히 붙이면, 경계선(`v`)을 지나는 가운데 길을 따라 위쪽 경로를 아래쪽 경로로 한 칸씩 넘겨 바깥 직사각형의 가환성을 증명할 수 있습니다.",
            bubbles: [
              { at: "axiom sq1 : v ∘ f = f' ∘ u", text: "왼쪽 사각형이 가환한다는 공리입니다." },
              { at: "axiom sq2 : w ∘ g = g' ∘ v", text: "오른쪽 사각형이 가환한다는 공리입니다." },
            ],
            task: { prompt: "파일을 실행해 초기 도식과 `outer_rectangle`의 실패 이유를 확인하세요.", check: ran },
          },
          {
            title: "추론 과정 보기로 사각형 관찰",
            pane: "category",
            text: "오른쪽 **𝒞 범주론** 패널의 **추론 과정** 보기에서 `assoc`으로 괄호를 바꿀 때 경로가 같다는 설명과 `rw` 치환 셀을 확인하세요.",
            bubbles: [
              { target: "cat-canvas", text: "사상 경로가 위/아래 두 길로 그려집니다." },
              { target: "cat-summary", text: "검증된 정리와 아직 남은 정리가 요약됩니다." },
            ],
          },
          {
            title: "연습: 바깥 직사각형 가환성 증명하기",
            pane: "category",
            text: "`w ∘ (g ∘ f)`를 `assoc_left`로 `(w ∘ g) ∘ f`로 묶은 뒤 `rw [sq2]`, 다시 `assoc`으로 `g' ∘ (v ∘ f)`를 만든 뒤 `rw [sq1]`, 마지막 `assoc` + `rfl`로 끝내세요.",
            bubbles: [{ at: ["  rfl", 3], text: "전술을 차례로 적으세요." }],
            task: {
              prompt: "`outer_rectangle`이 Q.E.D. ✓가 되게 하세요.",
              check: catProved("outer_rectangle"),
              hint: "`assoc_left` → `rw [sq2]` → `assoc` → `rw [sq1]` → `rfl` 순서입니다.",
              solution: [
                "theorem outer_rectangle : w ∘ (g ∘ f) = (g' ∘ f') ∘ u by\n  rfl",
                "theorem outer_rectangle : w ∘ (g ∘ f) = (g' ∘ f') ∘ u by\n  assoc_left\n  rw [sq2]\n  assoc\n  rw [sq1]\n  rfl",
              ],
            },
          },
        ],
      },
      {
        id: "cat-02-iso", title: "2. 증명 전략 ②: 역원의 유일성과 함자 보존", tag: "증명 전략 ②",
        summary: "양면 역원 샌드위치 전략(g1 = g1 ∘ (f ∘ g2) = (g1 ∘ f) ∘ g2 = g2)과 함자의 동형사상 보존을 증명합니다.",
        file: "/tutorials/category/02_iso_uniqueness.cat",
        code: String.raw`-- 전략 ②: 역사상의 유일성 증명 & 함자는 동형사상을 보존한다
category C, D
object A, B : C
morphism f : A -> B
morphism g1, g2 : B -> A
axiom left_inv : g1 ∘ f = id(A)
axiom right_inv : f ∘ g2 = id(B)

-- [연습 1: 유명 기본 정리] 왼쪽 역원 g1과 오른쪽 역원 g2가 모두 있으면 g1 = g2 로 유일합니다!
-- 전략: symm 또는 id_right 역방향 대신, g1 ∘ id(B) 에서 출발하기 위해
-- 먼저 보조정리 g1 = g1 ∘ (f ∘ g2) 를 거꾸로 쓰거나, 양변에서 출발하세요.
-- 실제로 여기서는 g1 ∘ (f ∘ g2) 를 두 가지 괄호로 계산해 보입니다:
theorem inv_unique_left : g1 ∘ (f ∘ g2) = g1 by
  rw [right_inv]
  id_right
  rfl

theorem inv_unique_right : (g1 ∘ f) ∘ g2 = g2 by
  rfl

-- [연습 2] 함자 F는 동형사상 u의 역원을 보존합니다: F(u) ∘ F(inv(u)) = id(F(B))
iso u : A <-> B
functor F : C -> D
theorem functor_preserves_iso : F(u) ∘ F(inv(u)) = id(F(B)) by
  rfl
`,
        steps: [
          {
            title: "샌드위치 전략과 동형 보존",
            text: "`g1 ∘ (f ∘ g2)`는 오른쪽부터 계산하면 `g1 ∘ id(B) = g1`이고, 결합법칙으로 `(g1 ∘ f) ∘ g2`로 묶으면 `id(A) ∘ g2 = g2`가 됩니다. 따라서 어떤 가역 사상의 역원도 **유일**합니다!",
            bubbles: [
              { at: "theorem inv_unique_left", text: "`right_inv`로 오른쪽 괄호를 소거합니다." },
              { at: "theorem inv_unique_right", text: "왼쪽 괄호 `(g1 ∘ f)`를 소거해야 합니다." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: inv_unique_right 증명",
            pane: "category",
            text: "`(g1 ∘ f) ∘ g2 = g2`를 `rw [left_inv]`, `id_left`, `rfl`로 증명하세요.",
            bubbles: [{ at: ["  rfl", 2], text: "앞에 `rw [left_inv]`와 `id_left`를 추가하세요." }],
            task: {
              prompt: "`inv_unique_right`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("inv_unique_right"),
              solution: [
                "theorem inv_unique_right : (g1 ∘ f) ∘ g2 = g2 by\n  rfl",
                "theorem inv_unique_right : (g1 ∘ f) ∘ g2 = g2 by\n  rw [left_inv]\n  id_left\n  rfl",
              ],
            },
          },
          {
            title: "연습 2: 함자의 동형사상 보존 증명",
            pane: "category",
            text: "`F(u) ∘ F(inv(u))`를 `functor_merge`로 `F(u ∘ inv(u))`로 합친 뒤 `iso_cancel`로 `F(id(B))`, 마지막 `functor_id`로 `id(F(B))`를 얻으세요!",
            bubbles: [{ at: "theorem functor_preserves_iso", text: "`functor_merge`, `iso_cancel`, `functor_id`, `rfl` 순서로 적으세요." }],
            task: {
              prompt: "`functor_preserves_iso`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("functor_preserves_iso"),
              solution: [
                "theorem functor_preserves_iso : F(u) ∘ F(inv(u)) = id(F(B)) by\n  rfl",
                "theorem functor_preserves_iso : F(u) ∘ F(inv(u)) = id(F(B)) by\n  functor_merge\n  iso_cancel\n  functor_id\n  rfl",
              ],
            },
          },
        ],
      },
      {
        id: "cat-03-universal", title: "3. 증명 전략 ③: 보편성(β/η)과 쌍대성", tag: "증명 전략 ③",
        summary: "곱(product)과 쌍대곱(coproduct)의 β-계산·η-유일성으로 곱 교환 자기동형(swap∘swap = id)을 증명합니다.",
        file: "/tutorials/category/03_universal.cat",
        code: String.raw`-- 전략 ③: 보편 성질(Universal Property) — β 축약과 η 유일성, 그리고 쌍대성
category C
object A, B : C
terminal One : C
morphism p, q : A -> One

-- 종단 대상(1)로 가는 사상은 유일합니다.
theorem term_unique : p = q by
  terminal_uniq
  rfl

-- 곱 P = A × A 와 교환 사상 swap = ⟨snd, fst⟩
product P of A, A
morphism swap : P -> P
axiom swap_def : swap = <snd, fst>

-- [연습 1: 보조정리] swap의 첫째 성분은 snd, 둘째 성분은 fst 입니다.
lemma swap_fst : fst ∘ swap = snd by
  rfl

lemma swap_snd : snd ∘ swap = fst by
  rfl

-- [연습 2: 정리] 교환 사상을 두 번 합성하면 항등 사상입니다: swap ∘ swap = id(P)
-- 전략: swap의 정의를 왼쪽에 펼쳐 <snd, fst> ∘ swap 으로 만든 뒤, product_eta가 아닌
-- 먼저 swap ∘ swap 에서 첫째·둘째 사영과의 합성이 같음을 보입니다:
-- 여기서는 직접 ⟨fst ∘ swap ∘ swap, snd ∘ swap ∘ swap⟩ 대신
-- product_eta의 역으로 <fst ∘ (swap ∘ swap), ...> 를 쓰는 대신,
-- product_beta + product_eta 로 ⟨fst ∘ id(P), snd ∘ id(P)⟩ = id(P) 형태를 확인합니다!
theorem swap_involution : <fst ∘ swap, snd ∘ swap> = swap by
  product_eta
  rfl

theorem swap_square_id : <fst ∘ <snd, fst> ∘ <snd, fst>, snd ∘ <snd, fst> ∘ <snd, fst>> = id(P) by
  rfl
`,
        steps: [
          {
            title: "β 규칙과 η 유일성",
            text: "보편 성질은 두 부분으로 이루어집니다: **존재(β)** `fst ∘ ⟨u, v⟩ = u`, 그리고 **유일(η)** `⟨fst ∘ h, snd ∘ h⟩ = h`. 두 규칙을 조합하면 동형·대칭 법칙이 화살표의 원소 없이 순수하게 증명됩니다.",
            bubbles: [
              { at: "product P of A, A", text: "곱 `P`와 두 사영 `fst : P → A`, `snd : P → A`를 자동 등록합니다." },
              { at: "terminal_uniq", text: "종단 대상으로 가는 임의의 두 사상 `p, q`를 유일 사상 `!(A)`로 같게 만듭니다." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: swap_fst와 swap_snd 증명",
            pane: "category",
            text: "`rw [swap_def]`로 `swap`을 `⟨snd, fst⟩`로 펼친 뒤 `product_beta`, `rfl`로 두 보조정리를 각각 증명하세요.",
            bubbles: [{ at: "lemma swap_fst", text: "두 보조정리에 `rw [swap_def]`, `product_beta`, `rfl`을 채우세요." }],
            task: {
              prompt: "`swap_fst`와 `swap_snd`가 모두 Q.E.D. ✓가 되게 하세요.",
              check: (c) => catProved("swap_fst")(c) === true && catProved("swap_snd")(c) === true || "swap_fst와 swap_snd를 모두 증명하세요.",
              solution: [
                "lemma swap_fst : fst ∘ swap = snd by\n  rfl\n\nlemma swap_snd : snd ∘ swap = fst by\n  rfl",
                "lemma swap_fst : fst ∘ swap = snd by\n  rw [swap_def]\n  product_beta\n  rfl\n\nlemma swap_snd : snd ∘ swap = fst by\n  rw [swap_def]\n  product_beta\n  rfl",
              ],
            },
          },
          {
            title: "연습 2: swap² = id(P) 증명하기",
            pane: "category",
            text: "이제 `⟨fst ∘ ⟨snd, fst⟩ ∘ ⟨snd, fst⟩, snd ∘ ⟨snd, fst⟩ ∘ ⟨snd, fst⟩⟩`에 `product_beta`를 네 번(또는 `normalize`) 적용하면 `⟨fst, snd⟩`가 되고, `product_eta`를 쓰면 `id(P)`가 됩니다!",
            bubbles: [{ at: "theorem swap_square_id", text: "`product_beta` 네 번 + `product_eta` + `rfl` (또는 `normalize` + `product_eta` + `rfl`)을 적으세요." }],
            task: {
              prompt: "`swap_square_id`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("swap_square_id"),
              hint: "`assoc_left`가 아니라 안쪽 `fst ∘ <snd, fst>`부터 축약해야 하므로 `assoc_left` + `product_beta` 또는 `normalize`를 먼저 써 보세요!",
              solution: [
                "theorem swap_square_id : <fst ∘ <snd, fst> ∘ <snd, fst>, snd ∘ <snd, fst> ∘ <snd, fst>> = id(P) by\n  rfl",
                "theorem swap_square_id : <fst ∘ <snd, fst> ∘ <snd, fst>, snd ∘ <snd, fst> ∘ <snd, fst>> = id(P) by\n  assoc_left\n  product_beta\n  product_beta\n  assoc_left\n  product_beta\n  product_beta\n  product_eta\n  rfl",
              ],
            },
          },
        ],
      },
      {
        id: "cat-04-interchange", title: "4. 유명 정리 ①: 고드망 교환 법칙", tag: "유명 정리 ① 고드망",
        summary: "수평 합성의 두 가지 정의가 같다는 고드망(Godement) 교환 법칙과 수평 합성의 자연성을 증명합니다.",
        file: "/tutorials/category/04_interchange.cat",
        code: String.raw`-- 유명 정리 ①: 고드망(Godement) 교환 법칙과 자연변환의 수평 합성
-- C --(F, G)--> D --(H, K)--> E 에서 α : F ⇒ G, β : H ⇒ K 일 때:
-- 수평 합성 (β * α)_A := K(α_A) ∘ β_{F(A)} = β_{G(A)} ∘ H(α_A)

category C, D, E
object A, B : C
morphism f : A -> B
functor F : C -> D
functor G : C -> D
functor H : D -> E
functor K : D -> E
nat alpha : F => G
nat beta : H => K

-- [연습 1: 고드망 보조정리] K(α(A)) ∘ β(F(A)) = β(G(A)) ∘ H(α(A))
-- (자연변환 β를 사상 α(A) : F(A) → G(A)에 적용한 자연성 사각형입니다!)
lemma godement_square : K(alpha(A)) ∘ beta(F(A)) = beta(G(A)) ∘ H(alpha(A)) by
  rfl

-- [연습 2: 본 정리] 수평 합성의 자연성
-- K(G(f)) ∘ K(alpha(A)) ∘ beta(F(A)) = beta(G(B)) ∘ H(F(f)) ∘ ... 경로가 가환함을 보이세요!
theorem horizontal_naturality : K(G(f)) ∘ K(alpha(A)) ∘ beta(F(A)) = beta(G(B)) ∘ H(alpha(B)) ∘ H(F(f)) by
  rfl
`,
        steps: [
          {
            title: "자연변환의 수평 합성",
            text: "수평 합성 `β * α`는 `K(α_A) ∘ β_{F(A)}`로 정의할 수도 있고 `β_{G(A)} ∘ H(α_A)`로 정의할 수도 있습니다. 두 정의가 같다는 사실이 **고드망 교환 법칙**입니다.",
            bubbles: [
              { at: "lemma godement_square", text: "먼저 `A`에서의 고드망 사각형을 증명합니다." },
              { at: "theorem horizontal_naturality", text: "그다음 임의의 `f : A → B`에 대해 합성도 자연성을 지킴을 증명합니다." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 고드망 사각형 godement_square 증명",
            pane: "category",
            text: "`beta`는 `H ⇒ K` 자연변환이므로 사상 `alpha(A) : F(A) → G(A)`에 대해 `naturality beta`를 적용할 수 있습니다.",
            bubbles: [{ at: ["  rfl", 1], text: "`naturality beta`, `rfl`을 적으세요." }],
            task: {
              prompt: "`godement_square`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("godement_square"),
              solution: [
                "lemma godement_square : K(alpha(A)) ∘ beta(F(A)) = beta(G(A)) ∘ H(alpha(A)) by\n  rfl",
                "lemma godement_square : K(alpha(A)) ∘ beta(F(A)) = beta(G(A)) ∘ H(alpha(A)) by\n  naturality beta\n  rfl",
              ],
            },
          },
          {
            title: "연습 2: 수평 합성의 자연성 정리 완성",
            pane: "category",
            text: "좌변 `K(G(f)) ∘ K(alpha(A)) ∘ beta(F(A))`에서 `rw [godement_square]` 또는 `functor_merge` → `naturality alpha` → `functor_comp` → `naturality beta`를 밟아 우변을 만드세요!",
            bubbles: [{ at: "theorem horizontal_naturality", text: "`functor_merge`, `naturality alpha`, `functor_comp`, `assoc`, `naturality beta`, `assoc`, `naturality beta`… 또는 `rw [godement_square]`를 활용해 보세요." }],
            task: {
              prompt: "`horizontal_naturality`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("horizontal_naturality"),
              hint: "`functor_merge`로 `K(G(f) ∘ alpha(A))`를 합친 뒤 `naturality alpha`, `functor_comp`, `assoc`, `naturality beta` 순서로 내려오면 깔끔합니다!",
              solution: [
                "theorem horizontal_naturality : K(G(f)) ∘ K(alpha(A)) ∘ beta(F(A)) = beta(G(B)) ∘ H(alpha(B)) ∘ H(F(f)) by\n  rfl",
                "theorem horizontal_naturality : K(G(f)) ∘ K(alpha(A)) ∘ beta(F(A)) = beta(G(B)) ∘ H(alpha(B)) ∘ H(F(f)) by\n  assoc_left\n  functor_merge\n  naturality alpha\n  functor_comp\n  assoc\n  naturality beta\n  assoc_left\n  naturality beta\n  rfl",
              ],
            },
          },
        ],
      },
      {
        id: "cat-05-adjunction", title: "5. 유명 정리 ②: 수반 함자 Hom-전단사 정리", tag: "유명 정리 ② 수반",
        summary: "수반 함자 F ⊣ G의 삼각 항등식(zig/zag)과 단위·쌍대단위 자연성으로 Hom(F(A), B) ≅ Hom(A, G(B)) 전단사를 증명합니다.",
        file: "/tutorials/category/05_adjunction.cat",
        code: String.raw`-- 유명 정리 ②: 수반 함자(Adjunction) F ⊣ G 의 Hom-집합 전단사
-- Φ(g) = G(g) ∘ eta(A)     : Hom_D(F(A), B) → Hom_C(A, G(B))
-- Ψ(h) = eps(B) ∘ F(h)     : Hom_C(A, G(B)) → Hom_D(F(A), B)

category C, D
object A : C
object B : D
adjunction F -| G : C <-> D unit eta counit eps
morphism g : F(A) -> B
morphism h : A -> G(B)

-- [연습 1] Ψ(Φ(g)) = g : eps(B) ∘ F(G(g) ∘ eta(A)) = g
-- 전략: functor_comp → naturality <- eps → assoc → zig → simp_id → rfl
theorem hom_left_inv : eps(B) ∘ F(G(g) ∘ eta(A)) = g by
  rfl

-- [연습 2] Φ(Ψ(h)) = h : G(eps(B) ∘ F(h)) ∘ eta(A) = h
-- 전략: functor_comp → assoc → naturality eta → zag → simp_id → rfl
theorem hom_right_inv : G(eps(B) ∘ F(h)) ∘ eta(A) = h by
  rfl
`,
        steps: [
          {
            title: "단위 η, 쌍대단위 ε, 삼각 항등식",
            text: "`adjunction F -| G`는 단위 `η : Id ⇒ G∘F`, 쌍대단위 `ε : F∘G ⇒ Id`, 그리고 두 삼각 항등식 `zig` (`ε_{F(A)} ∘ F(η_A) = id`), `zag` (`G(ε_B) ∘ η_{G(B)} = id`)를 제공합니다.",
            bubbles: [
              { at: "adjunction F -| G", text: "함자 F, G와 자연변환 eta, eps가 함께 등록됩니다." },
              { at: "theorem hom_left_inv", text: "치환 Φ 다음 역치환 Ψ를 적용하면 원래 사상 `g`로 돌아옴을 보입니다." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: hom_left_inv 증명",
            pane: "category",
            text: "`F(G(g) ∘ eta(A))`를 `functor_comp`로 펼친 뒤 `eps(B) ∘ F(G(g))`를 `naturality <- eps`로 `g ∘ eps(F(A))`로 넘기면 `zig` 패턴이 나타납니다!",
            bubbles: [{ at: ["  rfl", 1], text: "`functor_comp`, `naturality <- eps`, `assoc`, `zig`, `simp_id`, `rfl` 순서로 적으세요." }],
            task: {
              prompt: "`hom_left_inv`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("hom_left_inv"),
              solution: [
                "theorem hom_left_inv : eps(B) ∘ F(G(g) ∘ eta(A)) = g by\n  rfl",
                "theorem hom_left_inv : eps(B) ∘ F(G(g) ∘ eta(A)) = g by\n  functor_comp\n  naturality <- eps\n  assoc\n  zig\n  simp_id\n  rfl",
              ],
            },
          },
          {
            title: "연습 2: hom_right_inv 증명",
            pane: "category",
            text: "이제 쌍대 방향입니다. `functor_comp` → `assoc` → `naturality eta` → `zag` → `simp_id` → `rfl`로 `Hom(A, G(B))` 쪽 왕복 항등식도 완성하세요!",
            bubbles: [{ at: "theorem hom_right_inv", text: "전술을 채워 `hom_right_inv`를 완성하세요." }],
            task: {
              prompt: "`hom_right_inv`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("hom_right_inv"),
              solution: [
                "theorem hom_right_inv : G(eps(B) ∘ F(h)) ∘ eta(A) = h by\n  rfl",
                "theorem hom_right_inv : G(eps(B) ∘ F(h)) ∘ eta(A) = h by\n  functor_comp\n  assoc\n  naturality eta\n  zag\n  simp_id\n  rfl",
              ],
            },
          },
        ],
      },
      {
        id: "cat-06-monad", title: "6. 유명 정리 ③: 수반이 유도하는 모나드 (Huber 정리)", tag: "유명 정리 ③ 모나드",
        summary: "수반 함자 F ⊣ G에서 T = G∘F, η, μ = G(ε_F)가 모나드 공리(좌단위·우단위·결합법칙)를 만족함을 증명합니다.",
        file: "/tutorials/category/06_monad.cat",
        code: String.raw`-- 유명 정리 ③: Huber 정리 — 모든 수반 F ⊣ G 는 모나드 (T = G∘F, η, μ = G∘ε∘F) 를 유도한다.
category C, D
object A : C
adjunction F -| G : C <-> D unit eta counit eps

-- 1) 모나드 좌단위 법칙: μ_A ∘ η_{T(A)} = id_{T(A)}
theorem monad_left_unit : G(eps(F(A))) ∘ eta(G(F(A))) = id(G(F(A))) by
  zag
  rfl

-- [연습 1] 2) 모나드 우단위 법칙: μ_A ∘ T(η_A) = id_{T(A)}
-- 힌트: functor_merge → zig → functor_id → rfl
theorem monad_right_unit : G(eps(F(A))) ∘ G(F(eta(A))) = id(G(F(A))) by
  rfl

-- [연습 2] 3) 모나드 결합법칙 오각형: μ_A ∘ T(μ_A) = μ_A ∘ μ_{T(A)}
-- 힌트: functor_merge → naturality <- eps → functor_comp → rfl
theorem monad_assoc : G(eps(F(A))) ∘ G(F(G(eps(F(A))))) = G(eps(F(A))) ∘ G(eps(F(G(F(A))))) by
  rfl
`,
        steps: [
          {
            title: "모나드 3대 공리의 탄생",
            text: "`T = G∘F`라 놓으면 `η_A : A → T(A)`가 `return`이고 `μ_A = G(ε_{F(A)}) : T(T(A)) → T(A)`가 `join`입니다. 좌단위 공리는 이미 `zag` 한 줄로 증명되어 있습니다.",
            bubbles: [
              { at: "theorem monad_left_unit", text: "`G(eps(F(A))) ∘ eta(G(F(A)))`는 `zag` 삼각 항등식 그 자체입니다." },
              { at: "theorem monad_assoc", text: "모나드 결합법칙 `join ∘ fmap(join) = join ∘ join`입니다." },
            ],
            task: { prompt: "파일을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 모나드 우단위 법칙 증명",
            pane: "category",
            text: "`G(eps(F(A))) ∘ G(F(eta(A)))`에서 `functor_merge`로 바깥 `G`를 묶으면 안쪽에 `zig` 패턴이 드러납니다!",
            bubbles: [{ at: ["  rfl", 2], text: "`functor_merge`, `zig`, `functor_id`, `rfl` 순서로 적으세요." }],
            task: {
              prompt: "`monad_right_unit`이 Q.E.D. ✓가 되게 하세요.",
              check: catProved("monad_right_unit"),
              solution: [
                "theorem monad_right_unit : G(eps(F(A))) ∘ G(F(eta(A))) = id(G(F(A))) by\n  rfl",
                "theorem monad_right_unit : G(eps(F(A))) ∘ G(F(eta(A))) = id(G(F(A))) by\n  functor_merge\n  zig\n  functor_id\n  rfl",
              ],
            },
          },
          {
            title: "연습 2: 모나드 결합법칙 오각형 증명",
            pane: "category",
            text: "이제 `functor_merge`로 `G`를 묶은 뒤, 쌍대단위 `eps`의 자연성(`naturality <- eps`)을 적용하고 `functor_comp`로 다시 펼치면 결합법칙이 완성됩니다!",
            bubbles: [{ at: "theorem monad_assoc", text: "`functor_merge`, `naturality <- eps`, `functor_comp`, `rfl`을 적으세요." }],
            task: {
              prompt: "`monad_assoc`이 Q.E.D. ✓가 되게 하세요.",
              check: catProved("monad_assoc"),
              solution: [
                "theorem monad_assoc : G(eps(F(A))) ∘ G(F(G(eps(F(A))))) = G(eps(F(A))) ∘ G(eps(F(G(F(A))))) by\n  rfl",
                "theorem monad_assoc : G(eps(F(A))) ∘ G(F(G(eps(F(A))))) = G(eps(F(A))) ∘ G(eps(F(G(F(A))))) by\n  functor_merge\n  naturality <- eps\n  functor_comp\n  rfl",
              ],
            },
          },
        ],
      },
      {
        id: "cat-07-yoneda", title: "7. 유명 정리 ④: 요네다 보조정리 (2열)", tag: "유명 정리 ④ 요네다 · 2열",
        summary: "1열(.cat)에서 보편 원소 자연성 도식을 증명하고, 2열(.lean)에서 Nat(Hom(A,-), F) ≅ F(A) 전단사를 완성합니다.",
        file: "/tutorials/category/07_yoneda.cat",
        extraFiles: [
          {
            file: "/tutorials/category/07_YonedaSet.lean",
            code: String.raw`-- 요네다 보조정리의 Set-함자 전단사 증명: Nat(Hom(A, -), F) ≅ F(A)
structure SetFunctor where
  obj : Type → Type
  map : {X Y : Type} → (X → Y) → obj X → obj Y
  map_id : ∀ {X : Type} (x : obj X), map id x = x
  map_comp : ∀ {X Y Z : Type} (f : X → Y) (g : Y → Z) (x : obj X),
    map (fun a => g (f a)) x = map g (map f x)

structure HomNat (A : Type) (F : SetFunctor) where
  comp : {X : Type} → (A → X) → F.obj X
  natural : ∀ {X Y : Type} (f : X → Y) (g : A → X), F.map f (comp g) = comp (fun a => f (g a))

def yonedaPhi {A : Type} {F : SetFunctor} (α : HomNat A F) : F.obj A := α.comp id
def yonedaPsi {A : Type} {F : SetFunctor} (x : F.obj A) : HomNat A F where
  comp f := F.map f x
  natural f g := (F.map_comp g f x).symm

theorem yoneda_phi_psi {A : Type} {F : SetFunctor} (x : F.obj A) :
    yonedaPhi (yonedaPsi x) = x := by
  unfold yonedaPhi yonedaPsi
  exact F.map_id x

-- [연습 2: Lean 4] α가 f에 적용된 값이 곧 F.map f (α.comp id) 임을 증명하세요.
theorem yoneda_psi_phi {A : Type} {F : SetFunctor} (α : HomNat A F) {X : Type} (f : A → X) :
    (yonedaPsi (yonedaPhi α)).comp f = α.comp f := by
  sorry
`,
          },
        ],
        columns: ["/tutorials/category/07_yoneda.cat", "/tutorials/category/07_YonedaSet.lean"],
        code: String.raw`-- 유명 정리 ④: 요네다 보조정리(Yoneda Lemma)의 자연성 핵심 식
-- 사상 f : A -> X 를 항등사상 id(A) 의 합성 f ∘ id(A) 로 보면,
-- 자연변환 alpha : Hom(A, -) => F 의 성분 alpha(X)(f) 는 오직 alpha(A)(id_A) 로 결정됩니다!

category C, Set
object A, X : C
morphism f : A -> X
functor HomA : C -> Set
functor F : C -> Set
nat alpha : HomA => F

-- [연습 1: .cat] 자연성 사각형과 항등 사상 소거로 F(f) ∘ alpha(A) = alpha(X) ∘ HomA(f) 를 증명하세요.
theorem yoneda_naturality : F(f) ∘ alpha(A) = alpha(X) ∘ HomA(f ∘ id(A)) by
  rfl
`,
        steps: [
          {
            title: "요네다 아이디어: 도식 + 형식 증명 2열 보기",
            text: "1열(`.cat`)은 함자 `HomA`와 `F` 사이의 자연성 사각형을 도식으로 보여 주고, 2열(`.lean`)은 Set-함자에 대한 전단사 `Φ(Ψ(x)) = x`, `Ψ(Φ(α)) = α`를 Lean 4로 형식화합니다.",
            bubbles: [
              { at: "nat alpha : HomA => F", file: "/tutorials/category/07_yoneda.cat", text: "표현 함자 `Hom(A, -)`에서 임의의 함자 `F`로 가는 자연변환입니다." },
              { at: "def yonedaPhi", file: "/tutorials/category/07_YonedaSet.lean", text: "Φ(α)는 항등 사상 `id`에 α를 대입해 꺼낸 보편 원소 `α_A(id_A)`입니다." },
            ],
            task: { prompt: "먼저 1열 `.cat` 파일을 실행해 도식을 확인하세요.", check: ran },
          },
          {
            title: "연습 1 (.cat): 자연성으로 경로 옮기기",
            pane: "category",
            text: "1열에서 `naturality alpha`로 `F(f) ∘ alpha(A)`를 `alpha(X) ∘ HomA(f)`로 바꾼 뒤, 우변의 `id(A)`를 `simp_id`로 정리하세요.",
            bubbles: [{ at: "  rfl", file: "/tutorials/category/07_yoneda.cat", text: "`naturality alpha`, `simp_id`, `rfl` 순서로 적으세요." }],
            task: {
              prompt: "`yoneda_naturality`가 Q.E.D. ✓가 되게 하세요.",
              check: catProved("yoneda_naturality"),
              solution: {
                file: "/tutorials/category/07_yoneda.cat",
                find: "theorem yoneda_naturality : F(f) ∘ alpha(A) = alpha(X) ∘ HomA(f ∘ id(A)) by\n  rfl",
                replace: "theorem yoneda_naturality : F(f) ∘ alpha(A) = alpha(X) ∘ HomA(f ∘ id(A)) by\n  naturality alpha\n  simp_id\n  rfl",
              },
            },
          },
          {
            title: "연습 2 (.lean): 요네다 전단사 역방향 완성",
            pane: "lean",
            runFile: "/tutorials/category/07_YonedaSet.lean",
            text: "이제 **2열(`07_YonedaSet.lean`)**의 `yoneda_psi_phi`를 완성하고 2열의 **▶ 실행** 버튼(또는 아래 ▶ 실행)을 누르세요! `(yonedaPsi (yonedaPhi α)).comp f`를 펼치면 `F.map f (α.comp id)`가 되어 `α.natural f id`와 정확히 일치합니다.",
            bubbles: [{ at: "sorry", file: "/tutorials/category/07_YonedaSet.lean", text: "`unfold yonedaPsi yonedaPhi` 뒤 `exact α.natural f id`를 쓰세요." }],
            task: {
              prompt: "`07_YonedaSet.lean`을 `sorry` 없이 Lean 커널 검증 통과시키세요.",
              check: proved,
              hint: "`unfold yonedaPsi yonedaPhi` 후 목표가 `F.map f (α.comp id) = α.comp (fun a => f (id a))`로 바뀝니다.",
              solution: {
                file: "/tutorials/category/07_YonedaSet.lean",
                find: "sorry",
                replace: "unfold yonedaPsi yonedaPhi\n  exact α.natural f id",
              },
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 7. DEBUGGING (어디서 깨지는지 · 정확한 에러명/시그널 · 근본 원인 진단 + 수정)
   * ====================================================================== */
  const debugging = {
    id: "debugging", label: "디버깅", icon: "🐞", ext: "py",
    intro: "실제 디버거(Python · GDB · JDI)를 돌려 예외/시그널/panic이 발생한 정확한 줄 번호·에러명·근본 원인을 맞춘 뒤 버그를 고칩니다.",
    chapters: [
      {
        id: "dbg-01-py-index-zero", title: "1. Python: 경계값과 0 나누기 진단", tag: "Python · 에러명·줄 진단",
        summary: "IndexError가 터지는 정확한 줄과 에러명, 그 뒤에 숨은 ZeroDivisionError를 차례로 진단하고 수정합니다.",
        file: "/tutorials/debugging/01_py_window_bug.py",
        code: String.raw`# 01. 구간 평균을 구하는 함수에 두 개의 버그가 숨어 있습니다.
def positive_avg(nums):
    total = 0
    count = 0
    for i in range(len(nums) + 1):
        val = nums[i]
        if val > 0:
            total += val
            count += 1
    return total / count

print("avg1=", positive_avg([4, -2, 6]))
print("avg2=", positive_avg([-3, -1]))
`,
        steps: [
          {
            title: "실행해서 첫 번째 크래시 포착",
            text: "코드를 실행하면 예외 단계에서 멈춥니다. 오른쪽 패널의 **예외 발생** 단계와 변수 값을 확인하세요.",
            bubbles: [{ target: "run", text: "**▶ 실행 · 시각화**를 눌러 예외 발생 지점을 기록합니다." }],
            task: { prompt: "코드를 실행해 예외를 발생시키세요.", check: (c) => (c.ran && !c.ok) || ran(c) },
          },
          {
            title: "진단: 발생 줄 · 에러명 · 원인 맞추기",
            pane: "python",
            jump: (s) => s.event === "exception",
            text: "마지막 단계(`exception`)로 이동해 ① 몇 번째 줄에서 멈췄는지, ② 정확한 파이썬 예외 이름이 무엇인지, ③ 왜 생겼는지 맞추세요.",
            bubbles: [
              { target: "explain", text: "예외 이름과 메시지가 여기에 표시됩니다." },
              { target: "var:i", text: "멈춘 순간 인덱스 `i`가 몇인지 확인하세요." },
            ],
            task: {
              prompt: "예외 발생 줄(편집기 클릭 가능), 정확한 에러명, 원인을 모두 맞추세요.",
              questions: [
                {
                  id: "line1", kind: "line", label: "① 예외가 실제로 발생한 줄 번호는?",
                  at: "val = nums[i]",
                  wrongAt: [{ at: "for i in range(len(nums) + 1):", msg: "5행은 범위를 만든 줄이고, 실제 인덱스 접근 예외가 터진 줄은 바로 아래 `val = nums[i]`입니다!" }],
                },
                {
                  id: "err1", kind: "text", label: "② 발생한 정확한 파이썬 예외명은?",
                  placeholder: "예: TypeError",
                  accept: ["IndexError"],
                },
                {
                  id: "cause1", kind: "choice", label: "③ 이 예외의 정확한 원인은?",
                  options: [
                    "nums가 빈 리스트라서",
                    "range(len(nums) + 1)이 마지막 유효 인덱스보다 1 큰 수까지 돌기 때문",
                    "val > 0 비교 시 타입이 다르기 때문",
                  ],
                  answer: 1,
                  explanations: [
                    "첫 호출에서 nums는 [4, -2, 6]으로 길이가 3입니다.",
                    "",
                    "원소는 모두 int입니다.",
                  ],
                },
              ],
            },
          },
          {
            title: "첫 버그 수정 후 숨어 있던 두 번째 버그 진단",
            text: "5행의 `len(nums) + 1`을 `len(nums)`로 고치고 다시 실행해 보세요! 그러면 두 번째 호출 `positive_avg([-3, -1])`에서 또 다른 예외가 드러납니다.",
            bubbles: [{ at: "for i in range(len(nums) + 1):", text: "`+ 1`을 지우고 다시 실행하세요." }],
            task: {
              prompt: "인덱스 버그를 고쳐 실행한 뒤, 두 번째 예외의 줄과 정확한 에러명을 맞추세요.",
              questions: [
                { id: "line2", kind: "line", label: "① 두 번째 예외가 발생한 줄 번호는?", at: "return total / count" },
                { id: "err2", kind: "text", label: "② 두 번째 예외의 정확한 에러명은?", placeholder: "예: ValueError", accept: ["ZeroDivisionError"] },
              ],
              check: (c) => {
                if (!c.fresh) return "먼저 `+ 1`을 지운 뒤 ▶ 실행하세요.";
                if (!c.lastError.includes("ZeroDivisionError") && !c.stderr.includes("ZeroDivisionError")) {
                  return "첫 버그를 고치고 실행하면 ZeroDivisionError가 발생해야 합니다.";
                }
                return true;
              },
              solution: ["range(len(nums) + 1)", "range(len(nums))"],
            },
          },
          {
            title: "두 번째 버그까지 완전히 고치기",
            text: "양수가 하나도 없어 `count == 0`일 때는 `0.0`을 반환하도록 가드를 추가하세요.",
            bubbles: [{ at: "return total / count", text: "`return 0.0 if count == 0 else total / count`로 고치세요." }],
            task: {
              prompt: "모든 예외를 없애고 출력이 `avg1= 5.0` 과 `avg2= 0.0`이 되게 하세요.",
              check: freshOut("avg2= 0.0"),
              solution: ["    return total / count", "    return 0.0 if count == 0 else total / count"],
            },
          },
        ],
      },
      {
        id: "dbg-02-py-alias-rec", title: "2. Python: 얕은 복사 근본 원인과 RecursionError", tag: "Python · 근본 원인 추적",
        summary: "증상이 나타난 줄이 아닌 힙 참조 공유([[0]*3]*3) 근본 원인 줄을 찾고, 무한 재귀 RecursionError를 고칩니다.",
        file: "/tutorials/debugging/02_py_alias_recursion.py",
        code: String.raw`# 02. 2차원 보드 초기화 버그와 재귀 버그
board = [[0] * 3] * 3
board[0][1] = 1
diag_sum = board[0][0] + board[1][1] + board[2][2]

def countdown(n):
    if n <= 0:
        return 0
    return 1 + countdown(n)

print(board[1][1], countdown(3))
`,
        steps: [
          {
            title: "실행하고 자료구조 힙 보기",
            text: "코드를 실행하면 `countdown`에서 예외로 멈춥니다. 동시에 2~4행에서 만들어진 `board`의 힙 구조도 함께 기록됩니다.",
            bubbles: [{ target: "run", text: "**▶ 실행 · 시각화**를 누르세요." }],
            task: { prompt: "코드를 실행하세요.", check: (c) => (c.ran && !c.ok) || ran(c) },
          },
          {
            title: "증상 줄 vs 근본 원인 줄 구분하기",
            pane: "python", structMode: "structure",
            jump: (s) => s.line === 4,
            text: "4행(`diag_sum`) 단계의 자료구조 그림을 보세요! `board[0]`, `board[1]`, `board[2]` 세 칸이 **모두 같은 리스트 객체**를 가리켜 `board[0][1] = 1`인데 `board[1][1]`도 1이 되었습니다.",
            bubbles: [
              { target: "structure", text: "세 화살표가 하나의 `[0, 1, 0]` 상자를 공유하는지 확인하세요." },
              { at: "board = [[0] * 3] * 3", text: "리스트 곱셈 `* 3`은 내부 리스트를 새로 만들지 않고 같은 참조를 3번 복제합니다." },
            ],
            task: {
              prompt: "얕은 복사 버그의 **근본 원인** 줄과 무한 재귀의 에러명을 맞추세요.",
              questions: [
                {
                  id: "alias_line", kind: "line", label: "① board 행들이 같은 리스트를 공유하게 만든 근본 원인 줄은?",
                  at: "board = [[0] * 3] * 3",
                  wrongAt: [{ at: "board[0][1] = 1", msg: "3행은 증상이 드러난 대입일 뿐입니다. 세 행이 같은 객체를 가리키게 만든 2행을 보세요!" }],
                },
                {
                  id: "rec_line", kind: "line", label: "② 무한 재귀를 일으킨 재귀 호출 줄은?",
                  at: "return 1 + countdown(n)",
                },
                {
                  id: "rec_err", kind: "text", label: "③ 재귀 한도 초과 시 발생한 파이썬 에러명은?",
                  placeholder: "예: StackOverflowError",
                  accept: ["RecursionError"],
                },
              ],
            },
          },
          {
            title: "두 버그 모두 고치기",
            text: "`board`는 리스트 컴프리헨션 `[[0] * 3 for _ in range(3)]`으로 행마다 새 리스트를 만들고, `countdown(n)`은 `countdown(n - 1)`로 인자를 줄이세요.",
            bubbles: [
              { at: "board = [[0] * 3] * 3", text: "행마다 새 리스트를 만들도록 바꿉니다." },
              { at: "return 1 + countdown(n)", text: "`n - 1`로 줄어들게 바꿉니다." },
            ],
            task: {
              prompt: "두 버그를 고치고 실행해 `0 3`이 출력되게 하세요.",
              check: freshOut("0 3"),
              solution: [
                ["board = [[0] * 3] * 3", "board = [[0] * 3 for _ in range(3)]"],
                ["return 1 + countdown(n)", "return 1 + countdown(n - 1)"],
              ],
            },
          },
        ],
      },
      {
        id: "dbg-03-cpp-segfault", title: "3. C++ GDB: 널 포인터 역참조와 SIGSEGV", tag: "C++ GDB · SIGSEGV",
        summary: "GDB에서 연결 리스트 순회 중 nullptr 역참조로 발생하는 세그먼테이션 폴트(SIGSEGV)를 진단하고 고칩니다.",
        file: "/tutorials/debugging/03_cpp_segfault.cpp",
        code: String.raw`#include <iostream>

struct Node {
    int val;
    Node* next;
};

int tailValue(Node* head) {
    Node* cur = head;
    while (cur != nullptr) {
        if (cur->next == nullptr) return cur->val;
        cur = cur->next;
    }
    return 0;
}

int sumNextPairs(Node* head) {
    int acc = 0;
    for (Node* p = head; p != nullptr; p = p->next) {
        acc += p->next->val;
    }
    return acc;
}

int main() {
    Node n2{20, nullptr};
    Node n1{10, &n2};
    std::cout << "tail=" << tailValue(&n1) << " pair=" << sumNextPairs(&n1) << std::endl;
    return 0;
}
`,
        steps: [
          {
            title: "GDB로 치명적 시그널 포착하기",
            text: "C++에서 `nullptr`을 역참조(`->`)하면 운영체제가 프로세스를 강제 종료하며 치명적 시그널을 보냅니다. 실행해 보세요.",
            bubbles: [{ target: "run", text: "**▶ 실행 · 시각화**를 누르세요." }],
            task: { prompt: "코드를 실행해 크래시 단계를 확인하세요.", check: (c) => (c.ran && !c.ok) || ran(c) },
          },
          {
            title: "멈춘 줄 · 시그널명 · 원인 진단",
            pane: "python",
            jump: (s) => s.event === "exception",
            text: "마지막(`exception`) 단계에서 `p`의 값과 멈춘 줄, 그리고 GDB가 보고한 **시그널 이름**을 확인하세요.",
            bubbles: [
              { target: "explain", text: "치명적 시그널 이름(예: `SIG...`)이 표시됩니다." },
              { target: "var:p", text: "`p`가 `n2`를 가리킬 때 `p->next`가 `nullptr`인지 보세요." },
            ],
            task: {
              prompt: "크래시 줄, 정확한 시그널명, 원인을 맞추세요.",
              questions: [
                { id: "line", kind: "line", label: "① 널 포인터 역참조가 일어난 줄 번호는?", at: "acc += p->next->val;" },
                { id: "sig", kind: "text", label: "② 발생한 정확한 시그널명은?", placeholder: "예: SIGABRT", accept: ["SIGSEGV"] },
                {
                  id: "cause", kind: "choice", label: "③ 이 크래시가 발생한 정확한 원인은?",
                  options: [
                    "tailValue(&n1)가 무한 루프에 빠져 스택이 넘쳤기 때문",
                    "마지막 노드(p == &n2)에서 p->next가 nullptr인데 p->next->val을 역참조했기 때문",
                    "지역 변수 n1, n2가 힙에 할당되지 않았기 때문",
                  ],
                  answer: 1,
                  explanations: [
                    "tailValue는 정상 반환됩니다.",
                    "",
                    "스택 노드 주소 &n1, &n2는 main 실행 중 유효합니다.",
                  ],
                },
              ],
            },
          },
          {
            title: "널 가드 추가해 버그 고치기",
            text: "`for` 조건을 `p != nullptr && p->next != nullptr`로 고쳐 마지막 노드에서 멈추게 하세요.",
            bubbles: [{ at: "for (Node* p = head; p != nullptr; p = p->next)", text: "`p->next != nullptr` 조건을 추가하세요." }],
            task: {
              prompt: "크래시를 고쳐 출력이 `tail=20 pair=20`이 되게 하세요.",
              check: freshOut("tail=20 pair=20"),
              solution: ["for (Node* p = head; p != nullptr; p = p->next)", "for (Node* p = head; p != nullptr && p->next != nullptr; p = p->next)"],
            },
          },
        ],
      },
      {
        id: "dbg-04-java-npe", title: "4. Java JDI: NullPointerException 추적", tag: "Java JDI · 예외 진단",
        summary: "Map.get이 null을 반환한 뒤 메서드 호출에서 터지는 NullPointerException을 JDI로 진단하고 고칩니다.",
        file: "/tutorials/debugging/04_java_npe/Main.java",
        code: String.raw`import java.util.*;

public class Main {
    static int nameLength(Map<String, String> labels, String key) {
        String label = labels.get(key);
        return label.length();
    }

    public static void main(String[] args) {
        Map<String, String> labels = new HashMap<>();
        labels.put("a", "alpha");
        int n1 = nameLength(labels, "a");
        int n2 = nameLength(labels, "missing");
        System.out.println(n1 + "," + n2);
    }
}
`,
        steps: [
          {
            title: "JDI 예외 추적 실행",
            text: "`labels` 맵에 없는 키 `\"missing\"`을 조회할 때 무슨 일이 일어나는지 JDI 디버거로 실행해 보세요.",
            bubbles: [{ target: "run", text: "**▶ 실행 · 시각화**를 누르세요." }],
            task: { prompt: "코드를 실행해 미포착 예외를 확인하세요.", check: (c) => (c.ran && !c.ok) || ran(c) },
          },
          {
            title: "예외 줄 · 예외 클래스명 · 원인 진단",
            pane: "python",
            jump: (s) => s.event === "exception",
            text: "예외 단계에서 `label` 변수 값과 출력된 Java 예외 이름을 확인하세요.",
            bubbles: [
              { target: "var:label", text: "`label`의 값이 `null`인지 확인하세요." },
              { target: "stdout", text: "출력/오류 창에서 정확한 예외 클래스명을 확인하세요." },
            ],
            task: {
              prompt: "예외가 발생한 줄, 정확한 Java 예외명, 원인을 맞추세요.",
              questions: [
                {
                  id: "line", kind: "line", label: "① 예외가 실제로 발생한 줄 번호는?",
                  at: "return label.length();",
                  wrongAt: [{ at: "String label = labels.get(key);", msg: "`Map.get`은 없는 키에 대해 예외를 던지지 않고 `null`을 반환할 뿐입니다. 역참조한 다음 줄을 보세요!" }],
                },
                {
                  id: "err", kind: "text", label: "② 발생한 정확한 Java 예외 클래스명은?",
                  placeholder: "예: KeyNotFoundException",
                  accept: ["NullPointerException", "java.lang.NullPointerException"],
                },
                {
                  id: "cause", kind: "choice", label: "③ 이 예외의 정확한 원인은?",
                  options: [
                    "HashMap이 \"missing\" 키를 허용하지 않아서",
                    "labels.get(\"missing\")이 null을 반환했는데 null 체크 없이 .length()를 호출해서",
                    "n1 + \",\" + n2 문자열 연결 타입 오류 때문에",
                  ],
                  answer: 1,
                },
              ],
            },
          },
          {
            title: "안전하게 null 처리하기",
            text: "`label == null ? 0 : label.length()` 또는 `labels.getOrDefault(key, \"\").length()`로 고치세요.",
            bubbles: [{ at: "return label.length();", text: "`label == null ? 0 : label.length()`로 바꾸세요." }],
            task: {
              prompt: "예외를 고쳐 출력이 `5,0`이 되게 하세요.",
              check: freshOut("5,0"),
              solution: ["return label.length();", "return label == null ? 0 : label.length();"],
            },
          },
        ],
      },
      {
        id: "dbg-05-rust-overflow", title: "5. Rust GDB: usize 언더플로 panic 진단", tag: "Rust GDB · panic 진단",
        summary: "이진 탐색에서 mid == 0일 때 mid - 1이 일으키는 부호 없는 정수 언더플로 panic을 진단하고 고칩니다.",
        file: "/tutorials/debugging/05_rust_underflow.rs",
        code: String.raw`fn binary_search(arr: &[i32], target: i32) -> Option<usize> {
    let mut lo = 0usize;
    let mut hi = arr.len() - 1;
    while lo <= hi {
        let mid = lo + (hi - lo) / 2;
        if arr[mid] == target {
            return Some(mid);
        } else if arr[mid] < target {
            lo = mid + 1;
        } else {
            hi = mid - 1;
        }
    }
    None
}

fn main() {
    let nums = vec![10, 20, 30];
    println!("{:?}", binary_search(&nums, 5));
}
`,
        steps: [
          {
            title: "작은 값(5)을 찾을 때 터지는 panic",
            text: "배열의 최솟값 `10`보다 작은 `5`를 찾으면 `lo=0, hi=0, mid=0`일 때 `else` 분기로 들어가며 디버그 모드에서 panic이 발생합니다.",
            bubbles: [{ target: "run", text: "**▶ 실행 · 시각화**를 누르세요." }],
            task: { prompt: "코드를 실행해 panic을 확인하세요.", check: (c) => (c.ran && !c.ok) || ran(c) },
          },
          {
            title: "panic 줄 · 오류 키워드 · 원인 진단",
            pane: "python",
            jump: (s) => s.event === "exception",
            text: "마지막 panic 단계에서 `mid` 값, 멈춘 줄, panic 메시지를 확인하세요.",
            bubbles: [
              { target: "explain", text: "panic 메시지에 정확한 연산 오류가 적혀 있습니다." },
              { target: "var:mid", text: "`mid == 0`인데 `mid - 1`을 계산하면 `usize`에서 어떻게 될까요?" },
            ],
            task: {
              prompt: "panic 줄 번호, 오류 키워드, 원인을 맞추세요.",
              questions: [
                { id: "line", kind: "line", label: "① panic이 발생한 줄 번호는?", at: "hi = mid - 1;" },
                {
                  id: "msg", kind: "text", label: "② panic 메시지 안의 핵심 오류 문구는? (overflow 포함)",
                  placeholder: "예: attempt to subtract with overflow",
                  accept: ["attempt to subtract with overflow", "subtract with overflow", "overflow"],
                  substringMatch: true,
                },
                {
                  id: "cause", kind: "choice", label: "③ 이 panic의 정확한 원인은?",
                  options: [
                    "arr[mid]가 배열 길이를 넘어서",
                    "부호 없는 정수 usize인 mid가 0일 때 1을 빼서 언더플로가 발생했기 때문",
                    "vec![10, 20, 30]이 정렬되어 있지 않아서",
                  ],
                  answer: 1,
                },
              ],
            },
          },
          {
            title: "반개구간 [lo, hi) 또는 checked_sub로 고치기",
            text: "`if mid == 0 { return None; }` 가드를 추가하면 `0usize - 1` 언더플로가 원천 차단됩니다.",
            bubbles: [{ at: "hi = mid - 1;", text: "`if mid == 0 { return None; } hi = mid - 1;`로 고치세요." }],
            task: {
              prompt: "panic을 없애고 출력이 `None`이 되게 하세요.",
              check: freshOut("None"),
              solution: ["            hi = mid - 1;", "            if mid == 0 { return None; }\n            hi = mid - 1;"],
            },
          },
        ],
      },
    ],
  };

  /* ======================================================================
   * 8. FORMAL VERIFICATION (코드 ↔ Lean 4 정형 검증 · 2열 및 3열)
   * ====================================================================== */
  const verification = {
    id: "verification", label: "정형 검증", icon: "🛡", ext: "lean",
    intro: "실제 프로그램(Python·C++·Rust)을 2열·3열에 나란히 열어 두고, Lean 4 증명 보조기로 계약·루프 불변식·자료구조 불변식·정렬·컴파일러 정합성을 정형 검증합니다.",
    chapters: [
      {
        id: "verif-01-contracts", title: "1. 사전·사후 조건 계약 검증 (clamp)", tag: "계약 검증 · 2열",
        summary: "1열의 Python clamp 구현과 2열의 Lean 4 사후조건·멱등성 증명을 나란히 연결합니다.",
        file: "/tutorials/verification/Tutorial01Contracts.lean",
        extraFiles: [
          {
            file: "/tutorials/verification/01_clamp_impl.py",
            code: String.raw`# 01_clamp_impl.py — 검증 대상 구현 (테스트는 몇 개만 확인)
def clamp(lo: int, hi: int, x: int) -> int:
    assert lo <= hi, "사전조건: lo <= hi"
    if x < lo:
        return lo
    elif hi < x:
        return hi
    return x

# 단위 테스트는 유한한 예시만 확인하지만, Lean 4는 모든 (lo, hi, x)를 증명합니다.
for x in [-5, 0, 5, 12]:
    y = clamp(0, 10, x)
    assert 0 <= y <= 10 and clamp(0, 10, y) == y
print("sample-ok")
`,
          },
        ],
        columns: ["/tutorials/verification/01_clamp_impl.py", "/tutorials/verification/Tutorial01Contracts.lean"],
        code: String.raw`-- 1열의 Python clamp 함수를 Lean 4로 모델링하고 모든 입력에 대해 계약 검증
def clamp (lo hi x : Nat) : Nat :=
  if x < lo then lo else if hi < x then hi else x

-- 사후조건 ①: 사전조건 (lo ≤ hi) 하에서 결과는 항상 lo 이상입니다.
theorem clamp_ge (lo hi x : Nat) (h : lo ≤ hi) : lo ≤ clamp lo hi x := by
  unfold clamp
  split
  · exact Nat.le_refl lo
  · split
    · exact h
    · omega

-- [연습 1] 사후조건 ②: 결과는 항상 hi 이하입니다.
theorem clamp_le (lo hi x : Nat) (h : lo ≤ hi) : clamp lo hi x ≤ hi := by
  sorry

theorem clamp_eq_self (lo hi c : Nat) (h1 : lo ≤ c) (h2 : c ≤ hi) : clamp lo hi c = c := by
  unfold clamp
  split
  · omega
  · split
    · omega
    · rfl

-- [연습 2] 멱등성(Idempotence): 이미 범위 안으로 잘린 값을 다시 clamp해도 변하지 않습니다.
-- 힌트: clamp_eq_self 에 clamp_ge 와 clamp_le 를 넘겨 보세요!
theorem clamp_idempotent (lo hi x : Nat) (h : lo ≤ hi) :
    clamp lo hi (clamp lo hi x) = clamp lo hi x := by
  sorry
`,
        steps: [
          {
            title: "테스트의 한계 vs 정형 검증",
            text: "1열 Python은 몇 개 샘플 입력(`-5, 0, 5, 12`)만 검사합니다. 2열 Lean 4는 **사전조건 `lo ≤ hi`를 만족하는 무한히 많은 모든 자연수**에 대해 사후조건과 멱등성을 수학적으로 보장합니다.",
            bubbles: [
              { at: "def clamp(lo: int, hi: int, x: int) -> int:", file: "/tutorials/verification/01_clamp_impl.py", text: "검증하고자 하는 실제 구현입니다." },
              { at: "theorem clamp_ge", file: "/tutorials/verification/Tutorial01Contracts.lean", text: "`split`으로 `if-else` 분기를 모두 나누어 검증합니다." },
            ],
            task: { prompt: "2열의 `Tutorial01Contracts.lean`을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 상한 사후조건 clamp_le 증명",
            pane: "lean",
            text: "`clamp_ge`와 같은 패턴으로 `unfold clamp`, `split` 두 번을 써서 모든 분기에서 결과가 `hi` 이하임을 증명하세요.",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial01Contracts.lean", text: "`clamp_le`를 완성하고 실행하세요." }],
            task: {
              prompt: "`clamp_le`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("clamp_le"),
              solution: [
                "theorem clamp_le (lo hi x : Nat) (h : lo ≤ hi) : clamp lo hi x ≤ hi := by\n  sorry",
                "theorem clamp_le (lo hi x : Nat) (h : lo ≤ hi) : clamp lo hi x ≤ hi := by\n  unfold clamp\n  split\n  · exact h\n  · split\n    · exact Nat.le_refl hi\n    · omega",
              ],
            },
          },
          {
            title: "연습 2: 멱등성 정리 clamp_idempotent 증명",
            pane: "lean",
            text: "방금 증명한 `clamp_ge`·`clamp_le`를 `clamp_eq_self`에 전달하면 멱등성이 단 한 줄로 끝납니다!",
            bubbles: [{ at: "sorry", file: "/tutorials/verification/Tutorial01Contracts.lean", text: "`exact clamp_eq_self ...`로 채우세요." }],
            task: {
              prompt: "계약 검증 파일 전체가 `sorry` 없이 통과하게 하세요.",
              check: proved,
              solution: [
                "sorry",
                "exact clamp_eq_self lo hi (clamp lo hi x) (clamp_ge lo hi x h) (clamp_le lo hi x h)",
              ],
            },
          },
        ],
      },
      {
        id: "verif-02-refinement", title: "2. 루프 불변식과 정제 검증 (누적 합)", tag: "루프 불변식 · 2열",
        summary: "1열의 C++ while 누적기 루프가 2열의 수학적 명세 sumSpec과 모든 n에서 같음을 루프 불변식으로 증명합니다.",
        file: "/tutorials/verification/Tutorial02Refinement.lean",
        extraFiles: [
          {
            file: "/tutorials/verification/02_tail_sum.cpp",
            code: String.raw`// 02_tail_sum.cpp — 누적기(acc)를 쓰는 반복/꼬리재귀 구현
#include <iostream>

int sumTail(int n) {
    int acc = 0;
    while (n > 0) {
        acc = acc + n;
        n = n - 1;
    }
    return acc;
}

int main() {
    std::cout << sumTail(10) << std::endl;
    return 0;
}
`,
          },
        ],
        columns: ["/tutorials/verification/02_tail_sum.cpp", "/tutorials/verification/Tutorial02Refinement.lean"],
        code: String.raw`-- 1열 C++ while 루프를 꼬리재귀 sumAcc 로 모델링하고 수학적 명세 sumSpec 과 동치 증명
def sumSpec : Nat → Nat
  | 0 => 0
  | n + 1 => sumSpec n + (n + 1)

def sumAcc : Nat → Nat → Nat
  | 0, acc => acc
  | n + 1, acc => sumAcc n (acc + (n + 1))

def sumTail (n : Nat) : Nat := sumAcc n 0

-- [연습 1: 일반화된 루프 불변식] acc를 고정하지 않고 generalizing acc 로 귀납법을 씁니다!
-- 힌트: induction n generalizing acc with | zero => rfl | succ k ih => unfold sumAcc sumSpec; rw [ih (acc + (k + 1))]; omega
theorem sumAcc_inv (n acc : Nat) : sumAcc n acc = acc + sumSpec n := by
  sorry

-- [연습 2: 정제(Refinement) 정리] 최적화된 구현 sumTail n 이 명세 sumSpec n 과 완전히 같습니다.
theorem sumTail_correct (n : Nat) : sumTail n = sumSpec n := by
  sorry
`,
        steps: [
          {
            title: "왜 acc를 일반화해야 할까?",
            text: "1열 C++의 `while` 루프가 한 바퀴 돌 때마다 `acc`가 변합니다. 따라서 `acc = 0`일 때만 놓고 귀납법을 쓰면 귀납 가정이 약해서 풀리지 않고, 임의의 `acc`에 대한 **루프 불변식** `sumAcc n acc = acc + sumSpec n`을 먼저 증명해야 합니다.",
            bubbles: [
              { at: "acc = acc + n;", file: "/tutorials/verification/02_tail_sum.cpp", text: "상태 변환 `(n+1, acc) ↦ (n, acc + n + 1)`을 2열의 `sumAcc`가 그대로 표현합니다." },
              { at: "theorem sumAcc_inv", file: "/tutorials/verification/Tutorial02Refinement.lean", text: "`generalizing acc`가 루프 불변식 증명의 핵심입니다." },
            ],
            task: { prompt: "2열의 `Tutorial02Refinement.lean`을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 루프 불변식 sumAcc_inv 증명",
            pane: "lean",
            text: "`induction n generalizing acc`로 귀납 가정 `ih`가 모든 `acc`에 대해 성립하게 만든 뒤 `acc + (k + 1)`에 적용하세요.",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial02Refinement.lean", text: "`sumAcc_inv`를 완성하고 실행하세요." }],
            task: {
              prompt: "`sumAcc_inv`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("sumAcc_inv"),
              solution: [
                "theorem sumAcc_inv (n acc : Nat) : sumAcc n acc = acc + sumSpec n := by\n  sorry",
                "theorem sumAcc_inv (n acc : Nat) : sumAcc n acc = acc + sumSpec n := by\n  induction n generalizing acc with\n  | zero => rfl\n  | succ k ih =>\n    unfold sumAcc sumSpec\n    rw [ih (acc + (k + 1))]\n    omega",
              ],
            },
          },
          {
            title: "연습 2: 구현 = 명세 정제 정리 완성",
            pane: "lean",
            text: "이제 `sumTail n`을 펼치고 `sumAcc_inv n 0`을 적용하면 `0 + sumSpec n = sumSpec n`으로 즉시 닫힙니다.",
            bubbles: [{ at: "sorry", file: "/tutorials/verification/Tutorial02Refinement.lean", text: "`sumTail_correct`를 채우세요." }],
            task: {
              prompt: "정제 검증 파일이 `sorry` 없이 통과하게 하세요.",
              check: proved,
              solution: ["sorry", "unfold sumTail\n  rw [sumAcc_inv n 0]\n  omega"],
            },
          },
        ],
      },
      {
        id: "verif-03-sorted-insert", title: "3. 자료구조 불변식 검증 (정렬 삽입)", tag: "자료구조 불변식 · 2열",
        summary: "1열의 Rust insert_sorted 함수가 리스트 길이 +1 과 Sorted 불변식을 보존함을 Lean 4로 검증합니다.",
        file: "/tutorials/verification/Tutorial03SortedList.lean",
        extraFiles: [
          {
            file: "/tutorials/verification/03_sorted_insert.rs",
            code: String.raw`// 03_sorted_insert.rs — 오름차순 불변식을 유지하며 삽입하는 구현
fn insert_sorted(x: u32, xs: &[u32]) -> Vec<u32> {
    let mut out = Vec::with_capacity(xs.len() + 1);
    let mut inserted = false;
    for &y in xs {
        if !inserted && x <= y {
            out.push(x);
            inserted = true;
        }
        out.push(y);
    }
    if !inserted {
        out.push(x);
    }
    out
}

fn main() {
    println!("{:?}", insert_sorted(5, &[2, 4, 8]));
}
`,
          },
        ],
        columns: ["/tutorials/verification/03_sorted_insert.rs", "/tutorials/verification/Tutorial03SortedList.lean"],
        code: String.raw`-- 1열 Rust insert_sorted 의 자료구조 불변식(Sorted) 검증
inductive Sorted : List Nat → Prop where
  | nil : Sorted []
  | single (x : Nat) : Sorted [x]
  | cons {x y : Nat} {zs : List Nat} : x ≤ y → Sorted (y :: zs) → Sorted (x :: y :: zs)

def insertSorted (x : Nat) : List Nat → List Nat
  | [] => [x]
  | y :: ys => if x ≤ y then x :: y :: ys else y :: insertSorted x ys

-- [연습 1] 길이 불변식: 원소를 하나 삽입하면 길이가 정확히 1 늘어납니다.
theorem insertSorted_len (x : Nat) (xs : List Nat) :
    (insertSorted x xs).length = xs.length + 1 := by
  sorry

-- [연습 2] 정렬 불변식 보존: 이미 정렬된 리스트에 x를 넣어도 여전히 정렬되어 있습니다.
theorem insertSorted_sorted (x : Nat) (xs : List Nat) (h : Sorted xs) :
    Sorted (insertSorted x xs) := by
  induction h with
  | nil => exact Sorted.single x
  | single y =>
    unfold insertSorted
    split
    · exact Sorted.cons ‹_› (Sorted.single y)
    · exact Sorted.cons (by omega) (Sorted.single x)
  | @cons y z zs hyz hzs ih =>
    sorry
`,
        steps: [
          {
            title: "귀납적 불변식 Sorted",
            text: "`Sorted`는 '빈 리스트이거나, 원소가 1개이거나, 맨 앞 두 원소가 `x ≤ y`이고 꼬리가 `Sorted`인 경우'만 허용하는 귀납적 명제입니다.",
            bubbles: [
              { at: "inductive Sorted", file: "/tutorials/verification/Tutorial03SortedList.lean", text: "자료구조가 반드시 만족해야 할 정렬 불변식 정의입니다." },
              { at: "if !inserted && x <= y", file: "/tutorials/verification/03_sorted_insert.rs", text: "1열의 Rust 코드도 `x <= y`가 성립하는 첫 위치에 끼워 넣습니다." },
            ],
            task: { prompt: "2열의 `Tutorial03SortedList.lean`을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 길이 보존 insertSorted_len 증명",
            pane: "lean",
            text: "`xs`에 대한 귀납법(`induction xs`)과 `unfold insertSorted`, `split`으로 길이가 정확히 `xs.length + 1`임을 보이세요.",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial03SortedList.lean", text: "`insertSorted_len`을 완성하고 실행하세요." }],
            task: {
              prompt: "`insertSorted_len`이 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("insertSorted_len"),
              solution: [
                "theorem insertSorted_len (x : Nat) (xs : List Nat) :\n    (insertSorted x xs).length = xs.length + 1 := by\n  sorry",
                "theorem insertSorted_len (x : Nat) (xs : List Nat) :\n    (insertSorted x xs).length = xs.length + 1 := by\n  induction xs with\n  | nil => rfl\n  | cons y ys ih =>\n    unfold insertSorted\n    split\n    · rfl\n    · simp [ih]",
              ],
            },
          },
          {
            title: "연습 2: 정렬 불변식 보존 완성",
            pane: "lean",
            text: "`@cons y z zs` 경우에서 `x ≤ y`이면 `x :: y :: z :: zs`가 곧바로 정렬되고, `¬(x ≤ y)`이면 `y < x`이므로 `y :: insertSorted x (z :: zs)`가 정렬됨을 보이면 됩니다.",
            bubbles: [{ at: "sorry", file: "/tutorials/verification/Tutorial03SortedList.lean", text: "`cons` 분기의 `sorry`를 완성하세요." }],
            task: {
              prompt: "`insertSorted_sorted`까지 `sorry` 없이 검증되게 하세요.",
              check: proved,
              solution: [
                "sorry",
                "unfold insertSorted\n    by_cases hxy : x ≤ y\n    · simp [hxy]; exact Sorted.cons hxy (Sorted.cons hyz hzs)\n    · simp [hxy]\n      cases zs with\n      | nil =>\n        unfold insertSorted at ih ⊢\n        by_cases hxz : x ≤ z\n        · simp [hxz]; exact Sorted.cons (by omega) (Sorted.cons hxz (Sorted.single z))\n        · simp [hxz]; exact Sorted.cons hyz (Sorted.cons (by omega) (Sorted.single x))\n      | cons w ws =>\n        unfold insertSorted at ih ⊢\n        by_cases hxz : x ≤ z\n        · simp [hxz]; exact Sorted.cons (by omega) (Sorted.cons hxz hzs)\n        · simp [hxz] at ih ⊢; exact Sorted.cons hyz ih",
              ],
            },
          },
        ],
      },
      {
        id: "verif-04-insertion-sort", title: "4. 정렬 알고리즘 완전 정당성 검증", tag: "정렬 완전 검증 · 2열",
        summary: "Sorted만으로는 빈 리스트 반환 함수도 통과합니다! Sorted + 원소 개수 보존(countElem)으로 삽입 정렬을 완전 검증합니다.",
        file: "/tutorials/verification/Tutorial04InsertionSort.lean",
        extraFiles: [
          {
            file: "/tutorials/verification/04_insertion_sort.py",
            code: String.raw`# 04_insertion_sort.py — 검증할 삽입 정렬 구현
def insert_sorted(x, xs):
    out = []
    inserted = False
    for y in xs:
        if not inserted and x <= y:
            out.append(x)
            inserted = True
        out.append(y)
    if not inserted:
        out.append(x)
    return out

def insertion_sort(xs):
    res = []
    for x in xs:
        res = insert_sorted(x, res)
    return res

print(insertion_sort([5, 2, 4, 2, 1]))
`,
          },
        ],
        columns: ["/tutorials/verification/04_insertion_sort.py", "/tutorials/verification/Tutorial04InsertionSort.lean"],
        code: String.raw`-- 완전한 정렬 명세 = ① 결과가 Sorted 여야 하고 AND ② 각 값의 개수(중복 포함)가 보존되어야 함!
inductive Sorted : List Nat → Prop where
  | nil : Sorted []
  | single (x : Nat) : Sorted [x]
  | cons {x y : Nat} {zs : List Nat} : x ≤ y → Sorted (y :: zs) → Sorted (x :: y :: zs)

def insertSorted (x : Nat) : List Nat → List Nat
  | [] => [x]
  | y :: ys => if x ≤ y then x :: y :: ys else y :: insertSorted x ys

theorem insertSorted_sorted (x : Nat) (xs : List Nat) (h : Sorted xs) :
    Sorted (insertSorted x xs) := by
  induction h with
  | nil => exact Sorted.single x
  | single y =>
    unfold insertSorted; split
    · exact Sorted.cons ‹_› (Sorted.single y)
    · exact Sorted.cons (by omega) (Sorted.single x)
  | @cons y z zs hyz hzs ih =>
    unfold insertSorted
    by_cases hxy : x ≤ y
    · simp [hxy]; exact Sorted.cons hxy (Sorted.cons hyz hzs)
    · simp [hxy]
      cases zs with
      | nil =>
        unfold insertSorted at ih ⊢; by_cases hxz : x ≤ z
        · simp [hxz]; exact Sorted.cons (by omega) (Sorted.cons hxz (Sorted.single z))
        · simp [hxz]; exact Sorted.cons hyz (Sorted.cons (by omega) (Sorted.single x))
      | cons w ws =>
        unfold insertSorted at ih ⊢; by_cases hxz : x ≤ z
        · simp [hxz]; exact Sorted.cons (by omega) (Sorted.cons hxz hzs)
        · simp [hxz] at ih ⊢; exact Sorted.cons hyz ih

def insertionSort : List Nat → List Nat
  | [] => []
  | x :: xs => insertSorted x (insertionSort xs)

def countElem (v : Nat) : List Nat → Nat
  | [] => 0
  | x :: xs => (if x == v then 1 else 0) + countElem v xs

-- [연습 1] 정렬 성질: 모든 입력 xs에 대해 insertionSort xs 는 Sorted 입니다.
theorem insertionSort_sorted (xs : List Nat) : Sorted (insertionSort xs) := by
  sorry

-- [연습 2] 순열(개수 보존) 보조정리: insertSorted는 x의 개수만 +1 합니다.
theorem count_insert (v x : Nat) (xs : List Nat) :
    countElem v (insertSorted x xs) = (if x == v then 1 else 0) + countElem v xs := by
  sorry

-- [연습 3] 완전성 완성: 정렬 전과 정렬 후 모든 값 v의 빈도가 똑같습니다!
theorem insertionSort_count (v : Nat) (xs : List Nat) :
    countElem v (insertionSort xs) = countElem v xs := by
  sorry
`,
        steps: [
          {
            title: "불완전한 명세의 함정",
            text: "만약 `Sorted (sort xs)`만 검증하면, 항상 빈 리스트 `[]`만 돌려주는 엉터리 함수도 검증을 통과합니다! 진짜 정렬 정당성은 **`Sorted` + 순열 보존(`countElem`)** 두 가지를 모두 증명해야 완성됩니다.",
            bubbles: [
              { at: "def insertionSort", file: "/tutorials/verification/Tutorial04InsertionSort.lean", text: "1열의 Python 삽입 정렬을 리스트 재귀로 모델링했습니다." },
              { at: "def countElem", file: "/tutorials/verification/Tutorial04InsertionSort.lean", text: "특정 원소 `v`가 몇 번 들어 있는지 셉니다." },
            ],
            task: { prompt: "2열의 `Tutorial04InsertionSort.lean`을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 정렬 성질 insertionSort_sorted",
            pane: "lean",
            text: "`xs`에 대한 귀납법과 `insertSorted_sorted`로 `insertionSort_sorted`를 증명하세요.",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial04InsertionSort.lean", text: "`insertionSort_sorted`를 채우고 실행하세요." }],
            task: {
              prompt: "`insertionSort_sorted`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("insertionSort_sorted"),
              solution: [
                "theorem insertionSort_sorted (xs : List Nat) : Sorted (insertionSort xs) := by\n  sorry",
                "theorem insertionSort_sorted (xs : List Nat) : Sorted (insertionSort xs) := by\n  induction xs with\n  | nil => exact Sorted.nil\n  | cons x xs ih => exact insertSorted_sorted x (insertionSort xs) ih",
              ],
            },
          },
          {
            title: "연습 2: 원소 개수 보조정리 count_insert",
            pane: "lean",
            text: "`xs`에 대한 귀납법으로 `insertSorted x xs`가 `v`의 개수를 `(if x == v then 1 else 0)`만큼만 늘림을 증명하세요.",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial04InsertionSort.lean", text: "`count_insert`를 채우고 실행하세요." }],
            task: {
              prompt: "`count_insert`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("count_insert"),
              solution: [
                "theorem count_insert (v x : Nat) (xs : List Nat) :\n    countElem v (insertSorted x xs) = (if x == v then 1 else 0) + countElem v xs := by\n  sorry",
                "theorem count_insert (v x : Nat) (xs : List Nat) :\n    countElem v (insertSorted x xs) = (if x == v then 1 else 0) + countElem v xs := by\n  induction xs with\n  | nil => rfl\n  | cons y ys ih =>\n    unfold insertSorted; split\n    · rfl\n    · unfold countElem; rw [ih]; omega",
              ],
            },
          },
          {
            title: "연습 3: 순열 보존 본 정리 완성",
            pane: "lean",
            text: "`induction xs`와 `rw [count_insert, ih]`로 삽입 정렬의 완전 정당성을 마침내 완성하세요!",
            bubbles: [{ at: "sorry", file: "/tutorials/verification/Tutorial04InsertionSort.lean", text: "`insertionSort_count`를 채우세요." }],
            task: {
              prompt: "파일 전체가 `sorry` 없이 검증되게 하세요.",
              check: proved,
              solution: [
                "sorry",
                "induction xs with\n  | nil => rfl\n  | cons x xs ih =>\n    unfold insertionSort\n    rw [count_insert, ih]\n    rfl",
              ],
            },
          },
        ],
      },
      {
        id: "verif-05-compiler-vm", title: "5. 컴파일러 정합성 검증 (McCarthy–Painter, 3열)", tag: "컴파일러 검증 · 3열",
        summary: "1열(식 평가기) · 2열(스택 VM & 컴파일러) · 3열(Lean 4 정합성 증명)을 3열로 열어 컴파일러를 정형 검증합니다.",
        file: "/tutorials/verification/Tutorial05Compiler.lean",
        extraFiles: [
          {
            file: "/tutorials/verification/05_expr_eval.py",
            code: String.raw`# 1열: 산술 식 AST와 참조 해석기 (eval)
def val(n): return ("val", n)
def add(a, b): return ("add", a, b)
def mul(a, b): return ("mul", a, b)

def eval_expr(e):
    tag = e[0]
    if tag == "val":
        return e[1]
    if tag == "add":
        return eval_expr(e[1]) + eval_expr(e[2])
    return eval_expr(e[1]) * eval_expr(e[2])

expr = mul(add(val(2), val(3)), val(4))
print("eval=", eval_expr(expr))
`,
          },
          {
            file: "/tutorials/verification/05_stack_vm.py",
            code: String.raw`# 2열: 스택 가상 머신(VM)과 바이트코드 컴파일러
def compile_expr(e):
    tag = e[0]
    if tag == "val":
        return [("PUSH", e[1])]
    op = "ADD" if tag == "add" else "MUL"
    return compile_expr(e[1]) + compile_expr(e[2]) + [(op,)]

def run_vm(code, stack):
    stk = list(stack)
    for instr in code:
        if instr[0] == "PUSH":
            stk.append(instr[1])
        else:
            b = stk.pop()
            a = stk.pop()
            stk.append(a + b if instr[0] == "ADD" else a * b)
    return stk

sample = ("mul", ("add", ("val", 2), ("val", 3)), ("val", 4))
print("vm=", run_vm(compile_expr(sample), []))
`,
          },
        ],
        columns: [
          "/tutorials/verification/05_expr_eval.py",
          "/tutorials/verification/05_stack_vm.py",
          "/tutorials/verification/Tutorial05Compiler.lean",
        ],
        code: String.raw`-- 3열: 1열(eval)과 2열(compile + runVM)이 모든 식 e에 대해 일치함을 증명!
inductive Expr where
  | val : Nat → Expr
  | add : Expr → Expr → Expr
  | mul : Expr → Expr → Expr

def evalExpr : Expr → Nat
  | .val n => n
  | .add a b => evalExpr a + evalExpr b
  | .mul a b => evalExpr a * evalExpr b

inductive Instr where
  | push : Nat → Instr
  | addOp : Instr
  | mulOp : Instr

def stepVM (i : Instr) (stk : List Nat) : List Nat :=
  match i, stk with
  | .push n, s => n :: s
  | .addOp, b :: a :: s => (a + b) :: s
  | .mulOp, b :: a :: s => (a * b) :: s
  | _, s => s

def runVM : List Instr → List Nat → List Nat
  | [], stk => stk
  | i :: rest, stk => runVM rest (stepVM i stk)

def compile : Expr → List Instr
  | .val n => [.push n]
  | .add a b => compile a ++ compile b ++ [.addOp]
  | .mul a b => compile a ++ compile b ++ [.mulOp]

-- [연습 1] 코드 이어 붙이기 분배 법칙: runVM (p ++ q) stk = runVM q (runVM p stk)
theorem runVM_append (p q : List Instr) (stk : List Nat) :
    runVM (p ++ q) stk = runVM q (runVM p stk) := by
  sorry

-- [연습 2: 일반화된 스택 연속성 보조정리]
-- compile e 뒤에 임의의 후속 코드 code와 기존 스택 stk가 있어도, 결과는 evalExpr e 를 스택에 쌓고 code 를 실행한 것과 같습니다!
theorem compile_step (e : Expr) (code : List Instr) (stk : List Nat) :
    runVM (compile e ++ code) stk = runVM code (evalExpr e :: stk) := by
  sorry

-- [연습 3: McCarthy-Painter 컴파일러 정합성 정리]
theorem compiler_correct (e : Expr) : runVM (compile e) [] = [evalExpr e] := by
  sorry
`,
        steps: [
          {
            title: "3열로 보는 명세 · 구현 · 정형 검증",
            text: "화면이 **3열**로 열렸습니다! 1열은 AST 직접 평가(`eval`), 2열은 후위 스택 머신(`compile` + `run_vm`), 3열은 어떤 크기의 식 `e`를 컴파일해도 스택 머신이 정확히 `[evalExpr e]`를 남긴다는 **McCarthy–Painter 정리**입니다.",
            bubbles: [
              { at: "def eval_expr(e):", file: "/tutorials/verification/05_expr_eval.py", text: "1열: 트리를 재귀로 계산하는 명세입니다." },
              { at: "def run_vm(code, stack):", file: "/tutorials/verification/05_stack_vm.py", text: "2열: 명령어 목록을 순차 실행하는 스택 VM입니다." },
              { at: "theorem compiler_correct", file: "/tutorials/verification/Tutorial05Compiler.lean", text: "3열: 모든 `Expr`에 대해 두 실행 결과가 같음을 증명합니다." },
            ],
            task: { prompt: "3열의 `Tutorial05Compiler.lean`을 실행하세요.", check: ran },
          },
          {
            title: "연습 1: 명령어 연결 보조정리 runVM_append",
            pane: "lean",
            text: "`p`에 대한 귀납법(`induction p generalizing stk`)으로 `runVM (p ++ q) stk = runVM q (runVM p stk)`를 증명하세요.",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial05Compiler.lean", text: "`runVM_append`를 완성하고 실행하세요." }],
            task: {
              prompt: "`runVM_append`가 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("runVM_append"),
              hint: "`induction p generalizing stk with | nil => rfl | cons i rest ih => simp [runVM, ih]`",
              solution: [
                "theorem runVM_append (p q : List Instr) (stk : List Nat) :\n    runVM (p ++ q) stk = runVM q (runVM p stk) := by\n  sorry",
                "theorem runVM_append (p q : List Instr) (stk : List Nat) :\n    runVM (p ++ q) stk = runVM q (runVM p stk) := by\n  induction p generalizing stk with\n  | nil => rfl\n  | cons i rest ih => simp [runVM, ih]",
              ],
            },
          },
          {
            title: "연습 2: 일반화된 스택 연속성 compile_step",
            pane: "lean",
            text: "`compile (.add a b)`는 `(compile a ++ compile b) ++ [.addOp]`입니다. `List.append_assoc`으로 오른쪽으로 묶으면 `iha`, `ihb`가 연달아 적용되어 스택에 `evalExpr b :: evalExpr a :: stk`가 쌓이고 `.addOp`가 둘을 더합니다!",
            bubbles: [{ at: ["sorry", 1], file: "/tutorials/verification/Tutorial05Compiler.lean", text: "`compile_step`을 완성하고 실행하세요." }],
            task: {
              prompt: "`compile_step`이 커널 검증을 통과하게 하세요.",
              check: leanDeclProved("compile_step"),
              solution: [
                "theorem compile_step (e : Expr) (code : List Instr) (stk : List Nat) :\n    runVM (compile e ++ code) stk = runVM code (evalExpr e :: stk) := by\n  sorry",
                "theorem compile_step (e : Expr) (code : List Instr) (stk : List Nat) :\n    runVM (compile e ++ code) stk = runVM code (evalExpr e :: stk) := by\n  induction e generalizing code stk with\n  | val n => rfl\n  | add a b iha ihb =>\n    unfold compile evalExpr\n    rw [List.append_assoc, List.append_assoc, iha, ihb]; rfl\n  | mul a b iha ihb =>\n    unfold compile evalExpr\n    rw [List.append_assoc, List.append_assoc, iha, ihb]; rfl",
              ],
            },
          },
          {
            title: "연습 3: McCarthy–Painter 정리 완성",
            pane: "lean",
            text: "이제 `compile_step e [] []`와 `List.append_nil`로 컴파일러의 완전한 정합성을 증명하세요!",
            bubbles: [{ at: "sorry", file: "/tutorials/verification/Tutorial05Compiler.lean", text: "`compiler_correct`를 완성하세요." }],
            task: {
              prompt: "컴파일러 검증 파일 전체가 `sorry` 없이 통과하게 하세요.",
              check: proved,
              solution: [
                "sorry",
                "have h := compile_step e [] []\n  rw [List.append_nil] at h\n  exact h",
              ],
            },
          },
        ],
      },
    ],
  };

  return { languages: [python, cpp, java, rust, lean, category, debugging, verification] };
})();
