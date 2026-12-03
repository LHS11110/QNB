/-
  arith.py 함수들의 Lean 모델과 정리 (Lean 4 코어만 사용, Mathlib 불필요).

  * Python int는 크기 제한이 없으므로 Int로 모델링합니다.
  * sum_to · gcd는 인자가 0 이상이라는 전제(docstring)를 Nat으로 표현합니다.
  * while 반복문은 같은 갱신을 하는 꼬리 재귀 함수로 옮기고, 반복문 불변식을 정리로 증명합니다.
  * 정리 하나는 함수 하나에만 연결할 수 있습니다(1대1). sorry가 있으면 검증되지 않습니다.
-/
namespace QNBExample.Arith

/-- `clamp(x, lo, hi)` -/
def clamp (x lo hi : Int) : Int :=
  if x < lo then lo else if x > hi then hi else x

theorem clamp_spec (x lo hi : Int) (h : lo ≤ hi) :
    lo ≤ clamp x lo hi ∧ clamp x lo hi ≤ hi := by
  unfold clamp
  split <;> (try split) <;> omega

/-- `abs_diff(a, b)` -/
def absDiff (a b : Int) : Int :=
  if a > b then a - b else b - a

theorem abs_diff_spec (a b : Int) : absDiff a b = absDiff b a ∧ 0 ≤ absDiff a b := by
  unfold absDiff
  constructor <;> split <;> (try split) <;> omega

/-- `max3(a, b, c)` -/
def max3 (a b c : Int) : Int :=
  let m := if b > a then b else a
  if c > m then c else m

theorem max3_spec (a b c : Int) :
    a ≤ max3 a b c ∧ b ≤ max3 a b c ∧ c ≤ max3 a b c ∧
    (max3 a b c = a ∨ max3 a b c = b ∨ max3 a b c = c) := by
  unfold max3
  simp only []
  split <;> split <;> omega

/-- `sum_to`의 while 반복문: 상태 (i, total)에서 i < n 동안 total += i + 1; i += 1 -/
def sumLoop (n i total : Nat) : Nat :=
  if i < n then sumLoop n (i + 1) (total + (i + 1)) else total
termination_by n - i

/-- 반복문 불변식 2 · total = i · (i + 1) 이 유지되면 끝난 뒤 결과가 공식과 같다. -/
theorem sumLoop_invariant (n i total : Nat) (hi : i ≤ n) (ht : 2 * total = i * (i + 1)) :
    2 * sumLoop n i total = n * (n + 1) := by
  unfold sumLoop
  split
  · apply sumLoop_invariant n (i + 1) (total + (i + 1)) (by omega)
    rw [Nat.mul_add, ht]
    simp only [Nat.mul_add, Nat.add_mul, Nat.mul_one, Nat.one_mul]
    omega
  · have : i = n := by omega
    subst this
    exact ht
termination_by n - i

/-- `sum_to(n)` = 반복문을 i = 0, total = 0 에서 시작한 결과 -/
def sumTo (n : Nat) : Nat := sumLoop n 0 0

theorem sum_to_spec (n : Nat) : 2 * sumTo n = n * (n + 1) :=
  sumLoop_invariant n 0 0 (Nat.zero_le n) rfl

/-- `gcd`의 while 반복문: b ≠ 0 동안 (a, b) ← (b, a % b) -/
def gcdLoop (a b : Nat) : Nat :=
  if _h : b = 0 then a else gcdLoop b (a % b)
termination_by b
decreasing_by all_goals simp_wf; apply Nat.mod_lt; omega

theorem gcd_spec (a b : Nat) : gcdLoop a b = Nat.gcd a b := by
  unfold gcdLoop
  split
  · subst_vars
    simp
  · rename_i h
    rw [gcd_spec b (a % b), Nat.gcd_comm a b, Nat.gcd_rec b a, Nat.gcd_comm (a % b) b]
termination_by b
decreasing_by all_goals simp_wf; apply Nat.mod_lt; omega

end QNBExample.Arith
