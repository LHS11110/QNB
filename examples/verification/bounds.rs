// Lean 정형 검증 예제 (Rust) — 정리는 RustSpecs.lean
//
//   함수          Lean 정리               증명하는 성질
//   clamp_i64     clamp_rs_spec          lo ≤ hi 이면 결과는 [lo, hi] 안이고, 범위 안의 x는 그대로
//   gcd_u64       gcd_rs_spec            결과는 Nat.gcd a b 이며 a, b 를 모두 나눔
//   midpoint      midpoint_rs_spec       lo ≤ hi 이면 lo ≤ 결과 ≤ hi  (lo + (hi - lo) / 2 형태라 overflow 없음)
//
// 산술 overflow가 일어나지 않는 연산만 쓰므로 i64/u64를 Lean의 Int/Nat으로 정확히 모델링할 수 있습니다.
// arith.py의 clamp_spec은 이미 Python clamp에 연결되므로, Rust 쪽은 별도의 정리를 씁니다(1대1).

fn clamp_i64(x: i64, lo: i64, hi: i64) -> i64 {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

fn gcd_u64(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        let t = b;
        b = a % b;
        a = t;
    }
    a
}

fn midpoint(lo: i64, hi: i64) -> i64 {
    lo + (hi - lo) / 2
}

fn main() {
    println!("{} {} {}", clamp_i64(15, 0, 10), gcd_u64(84, 36), midpoint(3, 10));
}
