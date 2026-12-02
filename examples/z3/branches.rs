// Z3 분기 · 반복문 분석 예제 (Rust)  — 판정 표기는 branches.py 머리말 참고
// 함수 옆의 ▶ 버튼(분기 분석 탭)은 Z3가 찾은 입력으로 그 함수를 바로 디버깅합니다.

fn collatz(mut n: u64) -> u32 {
    let mut steps = 0;
    while n != 1 {                              // [z3: loop never]  n = 0 이면 영원히 0 → 무한 루프
        if n % 2 == 0 { n /= 2; } else { n = 3 * n + 1; } // [z3: both]
        steps += 1;
    }
    steps
}

fn sum_to(v: &[i32], k: usize) -> i32 {
    let mut total = 0;
    for i in 0..k {                             // [z3: loop ranking]  순위 함수 k - i
        total += v[i];                          // [z3: warn index]  k > v.len() 이면 범위 밖
    }
    for x in v.iter() {                         // [z3: loop ranking]
        if *x > 100 && *x < 50 {                // [z3: never]
            panic!("never");
        }
    }
    let flag = k > 3;
    if flag && k == 2 {                         // [z3: never]  flag 이면 k > 3
        return -1;
    }
    total
}

fn classify(t: i32) -> &'static str {
    if t < 0 {                                  // [z3: both]
        "freezing"
    } else if t < 20 {                          // [z3: both]
        "mild"
    } else if t >= 20 {                         // [z3: always]
        "hot"
    } else {
        "impossible"
    }
}
