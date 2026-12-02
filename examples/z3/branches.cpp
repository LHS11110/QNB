// Z3 분기 · 반복문 분석 예제 (C++)  — 판정 표기는 branches.py 머리말 참고
#include <vector>

int search(const std::vector<int>& v, int target) {
    int lo = 0, hi = (int)v.size() - 1;
    while (lo <= hi) {                         // [z3: loop ranking]  순위 함수 hi - lo
        int mid = lo + (hi - lo) / 2;
        if (v[mid] == target) return mid;      // [z3: both]
        else if (v[mid] < target) lo = mid + 1; // [z3: both]
        else hi = mid - 1;
    }
    return -1;
}

int check_unsigned(unsigned x, int y) {
    if (x < 0) {                               // [z3: never]  unsigned는 음수가 아님
        return 1;
    }
    for (int i = 0; i < 10; i++) {             // [z3: loop bounded]  정확히 10번
        if (i == 11) y = 0;                    // [z3: never]  i는 0..9
    }
    if (y > 0 && y < 100) {                    // [z3: both]
        if (y % 2 == 0 && y % 2 == 1) {        // [z3: never]
            return 2;
        }
    }
    return 100 / (y - 5);                      // [z3: warn div0]
}

int sign(int a) {
    if (a > 0) return 1;                       // [z3: both]
    else if (a < 0) return -1;                 // [z3: both]
    else if (a == 0) return 0;                 // [z3: always]  남은 경우는 a == 0 뿐
    return 42;
}
