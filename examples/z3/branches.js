// Z3 분기 · 반복문 분석 예제 (JavaScript)  — 판정 표기는 branches.py 머리말 참고
// JavaScript 숫자는 정수로 가정해 분석합니다.

function oddCheck(a, b) {
  let x = a * 2
  if (x % 2 === 1) return 1                // [z3: never]  짝수의 나머지는 0
  while (b > 0) { b = b - 1 }              // [z3: loop ranking]  순위 함수 b
  return a / b                             // [z3: warn div0]  반복 후 b ≤ 0, b = 0 가능
}

function fizz(n) {
  let out = 0
  for (let i = 1; i <= n; i++) {           // [z3: loop ranking]
    if (i % 15 === 0) out += 15            // [z3: both]
    else if (i % 5 === 0 && i % 3 === 0) out += 99 // [z3: never]  위에서 이미 15의 배수 처리
    else if (i % 3 === 0) out += 3         // [z3: both]
  }
  return out
}
