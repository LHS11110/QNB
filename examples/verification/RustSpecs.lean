/-
  bounds.rs 함수들의 Lean 모델과 정리.
  i64 → Int, u64 → Nat. (모델링한 연산들은 overflow가 없어 정확히 대응합니다.)
  Rust의 `/`는 0 쪽으로 버림이고 Lean Int의 `/`는 내림이지만, midpoint에서는 피제수 hi - lo ≥ 0 이라 같습니다.
-/
namespace QNBExample.Rust

def clampI64 (x lo hi : Int) : Int :=
  if x < lo then lo else if x > hi then hi else x

theorem clamp_rs_spec (x lo hi : Int) (h : lo ≤ hi) :
    lo ≤ clampI64 x lo hi ∧ clampI64 x lo hi ≤ hi ∧ (lo ≤ x → x ≤ hi → clampI64 x lo hi = x) := by
  unfold clampI64
  refine ⟨?_, ?_, ?_⟩ <;> split <;> (try split) <;> omega

def gcdU64 (a b : Nat) : Nat :=
  if _h : b = 0 then a else gcdU64 b (a % b)
termination_by b
decreasing_by all_goals simp_wf; apply Nat.mod_lt; omega

theorem gcdU64_eq (a b : Nat) : gcdU64 a b = Nat.gcd a b := by
  unfold gcdU64
  split
  · subst_vars
    simp
  · rename_i h
    rw [gcdU64_eq b (a % b), Nat.gcd_comm a b, Nat.gcd_rec b a, Nat.gcd_comm (a % b) b]
termination_by b
decreasing_by all_goals simp_wf; apply Nat.mod_lt; omega

theorem gcd_rs_spec (a b : Nat) :
    gcdU64 a b = Nat.gcd a b ∧ gcdU64 a b ∣ a ∧ gcdU64 a b ∣ b := by
  rw [gcdU64_eq]
  exact ⟨rfl, Nat.gcd_dvd_left a b, Nat.gcd_dvd_right a b⟩

def midpoint (lo hi : Int) : Int := lo + (hi - lo) / 2

theorem midpoint_rs_spec (lo hi : Int) (h : lo ≤ hi) : lo ≤ midpoint lo hi ∧ midpoint lo hi ≤ hi := by
  unfold midpoint
  omega

end QNBExample.Rust
