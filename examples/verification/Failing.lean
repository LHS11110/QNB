/-
  검증이 "실패"하는 예. arith.py의 is_even을 이 정리에 연결해 보세요.
  sorry로 증명을 건너뛰었기 때문에 Lean 검사를 통과한 정리 목록에 들어가지 않고,
  함수 카드에 "검증 실패"가 표시되며 초록 체크도 뜨지 않습니다.
  sorry를 아래 주석의 증명으로 바꾸고 "다시 검증"을 누르면 검증이 완료됩니다.
-/
namespace QNBExample.Failing

def isEven (n : Int) : Bool := n % 2 == 0

theorem is_even_spec (n : Int) : isEven (2 * n) = true := by
  sorry
  -- 증명:  unfold isEven; simp [Int.mul_emod_right]

end QNBExample.Failing
