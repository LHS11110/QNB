// Z3 분기 · 반복문 분석 예제 (Java)  — 판정 표기는 branches.py 머리말 참고
class Branches {
    static int grade(int score, boolean bonus) {
        if (bonus) score += 5;                        // [z3: both]
        if (score >= 90 && score < 0) return -1;      // [z3: never]
        int[] arr = new int[]{1, 2, 3};
        int sum = 0;
        for (int a : arr) { sum += a; }               // [z3: loop bounded]  배열 길이만큼 정확히 3번
        if (sum != 6) {                               // [z3: never]  1 + 2 + 3 = 6
            throw new IllegalStateException();
        }
        return score / (sum - 6);                     // [z3: warn div0]  sum - 6 은 언제나 0
    }

    static int parity(int n) {
        int s = 0;
        for (int i = 0; i != 7; i += 2) {             // [z3: loop never]  i는 짝수만 거쳐 7이 되지 않음
            s++;
        }
        return s;
    }

    static int halve(int n) {
        int steps = 0;
        while (n > 1) {                               // [z3: loop ranking]
            n = n / 2;
            steps++;
        }
        return steps;
    }
}
