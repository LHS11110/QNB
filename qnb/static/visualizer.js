"use strict";

window.QNBVisualizer = (() => {
  const $ = (id) => document.getElementById(id);

  let host = null;
  let activePane = "lean";
  let studioOpen = true;

  let leanViz = null;
  let leanStepIdx = 0;
  let leanTimer = null;
  let leanContext = { path: null, cell: null };

  let pyViz = null;
  let pyStepIdx = 0;
  let pyTimer = null;
  let pyContext = { path: null, cell: null };

  let catViz = null;
  let catStepIdx = 0;
  let catTimer = null;
  let catContext = { path: null, cell: null };
  let catMode = "derive";
  let catZoom = 1;
  let catPanX = 0;
  let catPanY = 0;
  let catEditor = null;
  let catSourceText = "";
  let catKeepEditOnRun = false;
  let catMigrateOpen = false;
  let catStoreCache = null;
  let catMigrateResult = null;

  let projectGraph = null;
  let projectData = null;
  let projectNodes = new Map();
  let selectedProjNode = null;
  let flowSteps = [];
  let flowIdx = -1;
  let flowTimer = null;
  let runtimeCallEdges = [];

  let structView = null;
  let structMode = "structure";

  let activeExampleFilter = "all";
  let lastCodeCursorKey = null;

  const EXAMPLES = [
    {
      id: "lean-induction",
      langGroup: "lean4",
      badge: "Lean 4 · 노트북",
      title: "수학적 귀납법과 증명 상태 변화",
      description: "0 + n = n을 귀납법으로 증명하면서 기저/귀납 사례의 가정(Context)과 목표(⊢)가 한 줄씩 바뀌는 과정을 봅니다.",
      entryPath: "/examples/lean_induction_tour.ipynb",
      runMode: "notebook-first-code",
      files: {
        "/examples/lean_induction_tour.ipynb": JSON.stringify({
          nbformat: 4,
          nbformat_minor: 5,
          metadata: { kernelspec: { name: "lean4", display_name: "Lean 4", language: "lean4" } },
          cells: [
            {
              id: "ex-lean-md-1",
              cell_type: "markdown",
              metadata: {},
              source: "# 귀납법으로 눈으로 보는 Lean 4 증명\n\n아래 셀을 실행(`Shift+Enter`)한 뒤 오른쪽 **⊢ Lean 4 증명** 패널에서 각 전술(`induction`, `rw`)을 눌러 가정과 목표가 어떻게 변하는지 확인해 보세요.",
            },
            {
              id: "ex-lean-code-1",
              cell_type: "code",
              metadata: { qnb_language: "lean4" },
              execution_count: null,
              outputs: [],
              source: [
                "theorem zero_add_tour (n : Nat) : 0 + n = n := by\n",
                "  induction n with\n",
                "  | zero =>\n",
                "    rfl\n",
                "  | succ k ih =>\n",
                "    rw [Nat.add_succ]\n",
                "    rw [ih]",
              ].join(""),
            },
            {
              id: "ex-lean-code-2",
              cell_type: "code",
              metadata: { qnb_language: "lean4" },
              execution_count: null,
              outputs: [],
              source: [
                "-- 앞 셀이 DB에 저장한 zero_add_tour를 자동으로 복원해 이어서 증명합니다.\n",
                "theorem zero_add_double (n : Nat) : (0 + n) + 0 = n := by\n",
                "  rw [zero_add_tour]\n",
                "  rfl",
              ].join(""),
            },
          ],
        }, null, 1) + "\n",
      },
    },
    {
      id: "category-naturality",
      langGroup: "category",
      badge: "Category · .cat 도식 증명",
      title: "자연변환(Naturality)과 함자 보존 법칙",
      description: "두 함자 F, G 사이의 자연변환 α가 만드는 가환 사각형과 함자 보존 법칙을 단계마다 가환 도식(사각형 · 삼각형)으로 보며 증명합니다.",
      entryPath: "/examples/naturality_square.cat",
      runMode: "plain",
      files: {
        "/examples/naturality_square.cat": [
          "category C, D",
          "object A, B, X : C",
          "morphism f : A -> B",
          "morphism g : B -> X",
          "functor F : C -> D",
          "functor G : C -> D",
          "nat alpha : F => G",
          "",
          "theorem naturality_comp : G(g ∘ f) ∘ alpha(A) = alpha(X) ∘ F(g) ∘ F(f) by",
          "  functor_comp",
          "  naturality alpha",
          "  assoc",
          "  naturality alpha",
          "  rfl",
          "",
        ].join("\n"),
      },
    },
    {
      id: "category-adjunction-product",
      langGroup: "category",
      badge: "Category · 노트북 (수반함자 & 곱)",
      title: "수반 함자(F ⊣ G) 삼각 항등식 & 곱 보편성",
      description: "단위 η와 쌍대단위 ε의 zig-zag 삼각 항등식, 그리고 곱 대상 A × B의 β/η 보편성을 병렬 노트북 셀에서 확인합니다.",
      entryPath: "/examples/category_adjunction_tour.ipynb",
      runMode: "notebook-first-code",
      files: {
        "/examples/category_adjunction_tour.ipynb": JSON.stringify({
          nbformat: 4,
          nbformat_minor: 5,
          metadata: { kernelspec: { name: "category", display_name: "Category Theory", language: "category" } },
          cells: [
            {
              id: "ex-cat-md-1",
              cell_type: "markdown",
              metadata: {},
              source: "# 범주론 증명 스튜디오\n\n`⇉ 병렬 전체 실행`을 누르면 아래 **수반 함자 셀**, **곱 보편성 셀**, **Lean 4 셀**을 동시에 검증할 수 있습니다.",
            },
            {
              id: "ex-cat-code-1",
              cell_type: "code",
              metadata: { qnb_language: "category" },
              execution_count: null,
              outputs: [],
              source: [
                "category C, D\n",
                "object A : C\n",
                "object B : D\n",
                "adjunction F -| G : C <-> D\n",
                "\n",
                "theorem triangle_zig_zag : eps(F(A)) ∘ F(eta(A)) ∘ id(F(A)) = id(F(A)) by\n",
                "  id_right\n",
                "  zig\n",
                "  rfl",
              ].join(""),
            },
            {
              id: "ex-cat-code-2",
              cell_type: "code",
              metadata: { qnb_language: "category" },
              execution_count: null,
              outputs: [],
              source: [
                "category C\n",
                "object X, A, B : C\n",
                "product P of A, B\n",
                "morphism u : X -> A\n",
                "morphism v : X -> B\n",
                "morphism h : X -> P\n",
                "\n",
                "theorem prod_beta_pair : fst ∘ <u, v> = u by\n",
                "  product_beta\n",
                "  rfl\n",
                "\n",
                "theorem prod_eta_uniq : <fst ∘ h, snd ∘ h> = h by\n",
                "  product_eta\n",
                "  rfl",
              ].join(""),
            },
          ],
        }, null, 1) + "\n",
      },
    },
    {
      id: "catdb-university",
      langGroup: "category",
      badge: "Category · 범주형 DB",
      title: "대학 스키마 · 경로 등식과 Δ 당김",
      description: "학과·교수·학생·강좌·수강 스키마를 범주로 선언하고, 경로 등식을 지키는 인스턴스를 지정 DB에 테이블로 저장한 뒤 경로 등식을 공리로 쓰는 증명과 Δ 학생 명부까지 봅니다.",
      entryPath: "/examples/university_db.cat",
      runMode: "plain",
      files: {
        "/examples/university_db.cat": [
          "-- 범주형 데이터베이스: 스키마 = 범주, 인스턴스 = 스키마에서 Set으로 가는 함자",
          "--   entity → 테이블,  fk → 외래 키 열,  attr → 값 열,  eq → 모든 행이 지켜야 할 가환 조건",
          "-- `in uni` 인스턴스는 검증을 통과하면 지정된 범주형 DB에 테이블 \"U.Student\" 등으로 저장됩니다.",
          "",
          "database uni",
          "",
          "schema Uni",
          "  entity Department, Professor, Student, Course, Enrollment",
          "  fk head : Department -> Professor",
          "  fk affiliation : Professor -> Department",
          "  fk major : Student -> Department",
          "  fk offeredBy : Course -> Department",
          "  fk taughtBy : Course -> Professor",
          "  fk student : Enrollment -> Student",
          "  fk course : Enrollment -> Course",
          "  attr title : Department -> String",
          "  attr pname : Professor -> String",
          "  attr sname : Student -> String",
          "  attr year : Student -> Int",
          "  attr cname : Course -> String",
          "  attr grade : Enrollment -> Float",
          "  eq headIn : affiliation ∘ head = id(Department)",
          "  eq teachesOwn : affiliation ∘ taughtBy = offeredBy",
          "",
          "instance U : Uni in uni",
          "  Department math { title = \"수학과\", head = noether }",
          "  Department cs { title = \"컴퓨터과학과\", head = turing }",
          "  Professor noether { pname = \"Emmy Noether\", affiliation = math }",
          "  Professor maclane { pname = \"Saunders Mac Lane\", affiliation = math }",
          "  Professor turing { pname = \"Alan Turing\", affiliation = cs }",
          "  Student kim { sname = \"김민준\", year = 2, major = math }",
          "  Student lee { sname = \"이서연\", year = 3, major = cs }",
          "  Student park { sname = \"박지호\", year = 1, major = math }",
          "  Course alg { cname = \"추상대수\", offeredBy = math, taughtBy = noether }",
          "  Course cat { cname = \"범주론\", offeredBy = math, taughtBy = maclane }",
          "  Course comp { cname = \"계산 이론\", offeredBy = cs, taughtBy = turing }",
          "  Enrollment e1 { student = kim, course = cat, grade = 4.3 }",
          "  Enrollment e2 { student = lee, course = comp, grade = 3.7 }",
          "  Enrollment e3 { student = lee, course = cat, grade = 4.0 }",
          "  Enrollment e4 { student = park, course = alg, grade = null }",
          "  -- 아래 줄의 주석을 풀고 실행하면, 수학과 강좌를 컴퓨터과학과 교수가 맡게 되어",
          "  -- 경로 등식 teachesOwn 위반 오류가 이 행에 표시되고 DB에는 아무것도 반영되지 않습니다.",
          "  -- Course topo { cname = \"위상수학\", offeredBy = math, taughtBy = turing }",
          "",
          "-- 스키마의 경로 등식은 `Uni.<이름>` 공리가 되어 증명에 쓸 수 있습니다.",
          "-- \"강좌 담당 교수가 속한 학과의 학과장이 속한 학과 = 강좌 개설 학과\"",
          "theorem headOfCourseDept : affiliation ∘ head ∘ affiliation ∘ taughtBy = offeredBy by",
          "  rw [Uni.teachesOwn]",
          "  assoc_left",
          "  rw [Uni.headIn]",
          "  id_left",
          "  rfl",
          "",
          "-- Δ(당김): 학생 명부 스키마로 옮깁니다. 학과 이름은 경로 title ∘ major 로 읽습니다.",
          "schema Roster",
          "  entity Row",
          "  attr name : Row -> String",
          "  attr dept : Row -> String",
          "  attr year : Row -> Int",
          "",
          "mapping R : Roster -> Uni",
          "  entity Row -> Student",
          "  attr name -> sname",
          "  attr dept -> title ∘ major",
          "  attr year -> year",
          "",
          "instance Students : Roster := delta R U in uni",
          "",
        ].join("\n"),
      },
    },
    {
      id: "catdb-migration",
      langGroup: "category",
      badge: "Category · 범주형 DB 노트북",
      title: "DB에 저장하고 불러와 Δ · Σ로 데이터 이전",
      description: "셀 1이 저장한 인스턴스를 셀 2가 DB에서 불러와 Δ로 강의 시간표를 만들고, 셀 3은 Σ chase로 지원자를 학생으로 옮겨 모르는 값을 새 원소로 채웁니다.",
      entryPath: "/examples/catdb_migration.ipynb",
      runMode: "notebook-first-code",
      files: {
        "/examples/catdb_migration.ipynb": JSON.stringify({
          nbformat: 4,
          nbformat_minor: 5,
          metadata: { kernelspec: { name: "category", display_name: "Category Theory", language: "category" } },
          cells: [
            { id: "ex-catdb-md-1", cell_type: "markdown", metadata: {}, source: "# 범주형 데이터베이스로 데이터 이전하기\n\n스키마는 범주, 인스턴스는 스키마에서 `Set`으로 가는 함자입니다. 각 셀은 **따로 검증**되며, 셀 사이의 데이터는 지정된 범주형 DB(`database uni`)를 통해서만 오갑니다.\n\n1. **셀 1** · 대학 스키마 `Uni`와 인스턴스 `U`를 검증해 DB 테이블 `\"U.Student\"` 등으로 저장합니다.\n2. **셀 2** · `from uni`로 `U`를 다시 읽고 Δ(당김)로 강의 시간표 `Timetable`을 만듭니다.\n3. **셀 3** · Σ(밀어내기)로 지원자를 학생으로 옮깁니다. 모르는 학과·학과장은 새 원소로 채워집니다.\n4. **셀 4** · 저장한 인스턴스를 삭제합니다.\n\n오른쪽 범주론 패널의 **저장소 보기**에서 저장된 테이블과 행 수, DB 안에서의 경로 등식 검사를 확인할 수 있습니다." },
            {
              id: "ex-catdb-code-1",
              cell_type: "code",
              metadata: { qnb_language: "category" },
              execution_count: null,
              outputs: [],
              source: [
                "database uni",
                "",
                "schema Uni",
                "  entity Department, Professor, Student, Course, Enrollment",
                "  fk head : Department -> Professor",
                "  fk affiliation : Professor -> Department",
                "  fk major : Student -> Department",
                "  fk offeredBy : Course -> Department",
                "  fk taughtBy : Course -> Professor",
                "  fk student : Enrollment -> Student",
                "  fk course : Enrollment -> Course",
                "  attr title : Department -> String",
                "  attr pname : Professor -> String",
                "  attr sname : Student -> String",
                "  attr year : Student -> Int",
                "  attr cname : Course -> String",
                "  attr grade : Enrollment -> Float",
                "  eq headIn : affiliation ∘ head = id(Department)",
                "  eq teachesOwn : affiliation ∘ taughtBy = offeredBy",
                "",
                "instance U : Uni in uni",
                "  Department math { title = \"수학과\", head = noether }",
                "  Department cs { title = \"컴퓨터과학과\", head = turing }",
                "  Professor noether { pname = \"Emmy Noether\", affiliation = math }",
                "  Professor maclane { pname = \"Saunders Mac Lane\", affiliation = math }",
                "  Professor turing { pname = \"Alan Turing\", affiliation = cs }",
                "  Student kim { sname = \"김민준\", year = 2, major = math }",
                "  Student lee { sname = \"이서연\", year = 3, major = cs }",
                "  Student park { sname = \"박지호\", year = 1, major = math }",
                "  Course alg { cname = \"추상대수\", offeredBy = math, taughtBy = noether }",
                "  Course cat { cname = \"범주론\", offeredBy = math, taughtBy = maclane }",
                "  Course comp { cname = \"계산 이론\", offeredBy = cs, taughtBy = turing }",
                "  Enrollment e1 { student = kim, course = cat, grade = 4.3 }",
                "  Enrollment e2 { student = lee, course = comp, grade = 3.7 }",
                "  Enrollment e3 { student = lee, course = cat, grade = 4.0 }",
                "  Enrollment e4 { student = park, course = alg, grade = null }",
                "",
              ].join("\n"),
            },
            { id: "ex-catdb-md-2", cell_type: "markdown", metadata: {}, source: "셀 1을 실행한 뒤 실행하세요. 스키마는 셀마다 다시 선언하고, 데이터는 DB에서 불러옵니다." },
            {
              id: "ex-catdb-code-2",
              cell_type: "code",
              metadata: { qnb_language: "category" },
              execution_count: null,
              outputs: [],
              source: [
                "database uni",
                "",
                "schema Uni",
                "  entity Department, Professor, Student, Course, Enrollment",
                "  fk head : Department -> Professor",
                "  fk affiliation : Professor -> Department",
                "  fk major : Student -> Department",
                "  fk offeredBy : Course -> Department",
                "  fk taughtBy : Course -> Professor",
                "  fk student : Enrollment -> Student",
                "  fk course : Enrollment -> Course",
                "  attr title : Department -> String",
                "  attr pname : Professor -> String",
                "  attr sname : Student -> String",
                "  attr year : Student -> Int",
                "  attr cname : Course -> String",
                "  attr grade : Enrollment -> Float",
                "  eq headIn : affiliation ∘ head = id(Department)",
                "  eq teachesOwn : affiliation ∘ taughtBy = offeredBy",
                "",
                "-- 셀 1이 저장한 테이블을 DB에서 다시 읽습니다. 스키마가 다르면 거부됩니다.",
                "instance U : Uni from uni",
                "",
                "schema Teaching",
                "  entity Lecture, Teacher",
                "  fk by : Lecture -> Teacher",
                "  attr lecture : Lecture -> String",
                "  attr teacher : Teacher -> String",
                "  attr dept : Teacher -> String",
                "",
                "mapping T : Teaching -> Uni",
                "  entity Lecture -> Course",
                "  entity Teacher -> Professor",
                "  fk by -> taughtBy",
                "  attr lecture -> cname",
                "  attr teacher -> pname",
                "  attr dept -> title ∘ affiliation",
                "",
                "instance Timetable : Teaching := delta T U in uni",
                "",
              ].join("\n"),
            },
            {
              id: "ex-catdb-code-3",
              cell_type: "code",
              metadata: { qnb_language: "category" },
              execution_count: null,
              outputs: [],
              source: [
                "database uni",
                "",
                "schema Uni",
                "  entity Department, Professor, Student, Course, Enrollment",
                "  fk head : Department -> Professor",
                "  fk affiliation : Professor -> Department",
                "  fk major : Student -> Department",
                "  fk offeredBy : Course -> Department",
                "  fk taughtBy : Course -> Professor",
                "  fk student : Enrollment -> Student",
                "  fk course : Enrollment -> Course",
                "  attr title : Department -> String",
                "  attr pname : Professor -> String",
                "  attr sname : Student -> String",
                "  attr year : Student -> Int",
                "  attr cname : Course -> String",
                "  attr grade : Enrollment -> Float",
                "  eq headIn : affiliation ∘ head = id(Department)",
                "  eq teachesOwn : affiliation ∘ taughtBy = offeredBy",
                "",
                "schema Applicants",
                "  entity Applicant",
                "  attr name : Applicant -> String",
                "",
                "mapping A : Applicants -> Uni",
                "  entity Applicant -> Student",
                "  attr name -> sname",
                "",
                "instance Apply : Applicants",
                "  Applicant a1 { name = \"최하늘\" }",
                "  Applicant a2 { name = \"정우진\" }",
                "",
                "-- Σ_A : 지원자를 학생으로 밀어 보냅니다. 전공 학과와 그 학과장은 아직 모르므로",
                "-- major(a1), head(major(a1)) 같은 새 원소(labelled null)가 생기고, 경로 등식 headIn 때문에",
                "-- affiliation(head(major(a1))) 는 다시 major(a1) 로 합쳐집니다.",
                "instance Admitted : Uni := sigma A Apply in uni",
                "",
              ].join("\n"),
            },
            { id: "ex-catdb-md-3", cell_type: "markdown", metadata: {}, source: "정리: 이 셀을 실행하면 위에서 저장한 테이블이 모두 삭제됩니다." },
            {
              id: "ex-catdb-code-4",
              cell_type: "code",
              metadata: { qnb_language: "category" },
              execution_count: null,
              outputs: [],
              source: [
                "database uni",
                "",
                "-- 저장된 인스턴스와 테이블을 지웁니다. 삭제는 워크스페이스 소유자만 할 수 있습니다.",
                "drop Admitted from uni",
                "drop Timetable from uni",
                "drop U from uni",
                "",
              ].join("\n"),
            },
          ],
        }, null, 1) + "\n",
      },
    },
    {
      id: "lean-logic",
      langGroup: "lean4",
      badge: "Lean 4 · 파일",
      title: "명제 논리 퍼즐 · 가설 분해와 목표 구성",
      description: "intro, cases, constructor, left/right 전술이 논리곱(∧)·논리합(∨) 가정을 어떻게 분해하고 목표를 닫는지 단계별로 봅니다.",
      entryPath: "/examples/lean_logic_puzzle.lean",
      runMode: "plain",
      files: {
        "/examples/lean_logic_puzzle.lean": [
          "-- 각 줄에 커서를 두거나 ▶ 실행 · 시각화를 누르면 오른쪽에서 증명 상태가 변화합니다.",
          "theorem and_comm_puzzle (P Q : Prop) : P ∧ Q → Q ∧ P := by",
          "  intro h",
          "  rcases h with ⟨hp, hq⟩",
          "  constructor",
          "  · exact hq",
          "  · exact hp",
          "",
          "theorem or_dist_puzzle (P Q R : Prop) : P ∧ (Q ∨ R) → (P ∧ Q) ∨ (P ∧ R) := by",
          "  intro h",
          "  rcases h with ⟨hp, hqr⟩",
          "  cases hqr with",
          "  | inl hq =>",
          "    left",
          "    exact ⟨hp, hq⟩",
          "  | inr hr =>",
          "    right",
          "    exact ⟨hp, hr⟩",
          "",
        ].join("\n"),
      },
    },
    {
      id: "python-mergesort",
      langGroup: "python",
      badge: "Python · 알고리즘",
      title: "재귀 호출 스택과 병합 정렬 과정",
      description: "분할 정복 재귀 호출이 스택에 쌓이고 풀리며 작은 배열 조각이 정렬되어 합쳐지는 과정을 한 줄씩 되감아 봅니다.",
      entryPath: "/examples/python_divide_conquer.py",
      runMode: "plain",
      files: {
        "/examples/python_divide_conquer.py": [
          "def merge(left, right):",
          "    merged = []",
          "    i = 0",
          "    j = 0",
          "    while i < len(left) and j < len(right):",
          "        if left[i] <= right[j]:",
          "            merged.append(left[i])",
          "            i += 1",
          "        else:",
          "            merged.append(right[j])",
          "            j += 1",
          "    merged.extend(left[i:])",
          "    merged.extend(right[j:])",
          "    return merged",
          "",
          "def merge_sort(arr):",
          "    if len(arr) <= 1:",
          "        return arr",
          "    mid = len(arr) // 2",
          "    left_sorted = merge_sort(arr[:mid])",
          "    right_sorted = merge_sort(arr[mid:])",
          "    return merge(left_sorted, right_sorted)",
          "",
          "numbers = [38, 27, 43, 3, 9]",
          "sorted_numbers = merge_sort(numbers)",
          "print('원본:', numbers)",
          "print('정렬:', sorted_numbers)",
          "",
        ].join("\n"),
      },
    },
    {
      id: "python-orbit-project",
      langGroup: "python",
      badge: "Python · 멀티파일 프로젝트",
      title: "2D 중력 궤도 시뮬레이터 (3개 파일 연동)",
      description: "vector2d.py, body.py, simulate.py가 서로 import·호출하며 객체를 갱신하는 흐름을 실행 추적과 프로젝트 그래프로 동시에 봅니다.",
      entryPath: "/examples/orbit_sim/simulate.py",
      runMode: "plain-and-project",
      projectPath: "/examples/orbit_sim",
      files: {
        "/examples/orbit_sim/vector2d.py": [
          "class Vec2:",
          "    def __init__(self, x, y):",
          "        self.x = x",
          "        self.y = y",
          "",
          "    def add(self, other):",
          "        return Vec2(self.x + other.x, self.y + other.y)",
          "",
          "    def scale(self, factor):",
          "        return Vec2(self.x * factor, self.y * factor)",
          "",
        ].join("\n"),
        "/examples/orbit_sim/body.py": [
          "from vector2d import Vec2",
          "",
          "class Body:",
          "    def __init__(self, name, pos, vel):",
          "        self.name = name",
          "        self.pos = pos",
          "        self.vel = vel",
          "",
          "    def step(self, accel, dt):",
          "        self.vel = self.vel.add(accel.scale(dt))",
          "        self.pos = self.pos.add(self.vel.scale(dt))",
          "",
        ].join("\n"),
        "/examples/orbit_sim/simulate.py": [
          "from vector2d import Vec2",
          "from body import Body",
          "",
          "def gravity_accel(pos):",
          "    r2 = pos.x * pos.x + pos.y * pos.y + 0.5",
          "    inv = -4.0 / r2",
          "    return Vec2(pos.x * inv, pos.y * inv)",
          "",
          "def run_simulation(steps):",
          "    probe = Body('Probe', Vec2(2.0, 0.0), Vec2(0.0, 1.4))",
          "    history = []",
          "    for tick in range(steps):",
          "        acc = gravity_accel(probe.pos)",
          "        probe.step(acc, 0.25)",
          "        history.append((round(probe.pos.x, 3), round(probe.pos.y, 3)))",
          "    return history",
          "",
          "trajectory = run_simulation(4)",
          "for step_no, coord in enumerate(trajectory, 1):",
          "    print(f'step {step_no}: pos={coord}')",
          "",
        ].join("\n"),
      },
    },
    {
      id: "cpp-pointers-list",
      langGroup: "cpp",
      badge: "C++17 · 포인터 & 힙 연결 리스트",
      title: "포인터 연결과 단일 연결 리스트 뒤집기",
      description: "new로 생성한 Node 힙 객체와 포인터 변수(head, prev, curr)의 주소가 한 줄씩 어떻게 이어지고 뒤집히는지 GDB 추적으로 봅니다.",
      entryPath: "/examples/cpp_pointers_list/main.cpp",
      runMode: "plain",
      projectPath: "/examples/cpp_pointers_list",
      files: {
        "/examples/cpp_pointers_list/main.cpp": [
          "#include <iostream>",
          "",
          "struct Node {",
          "    int val;",
          "    Node* next;",
          "    Node(int v, Node* n) : val(v), next(n) {}",
          "};",
          "",
          "Node* pushFront(Node* head, int v) {",
          "    return new Node(v, head);",
          "}",
          "",
          "Node* reverseList(Node* head) {",
          "    Node* prev = nullptr;",
          "    Node* curr = head;",
          "    while (curr != nullptr) {",
          "        Node* next = curr->next;",
          "        curr->next = prev;",
          "        prev = curr;",
          "        curr = next;",
          "    }",
          "    return prev;",
          "}",
          "",
          "int main() {",
          "    Node* head = nullptr;",
          "    for (int v : {10, 20, 30}) {",
          "        head = pushFront(head, v);",
          "    }",
          "    head = reverseList(head);",
          "    int sum = 0;",
          "    for (Node* p = head; p != nullptr; p = p->next) {",
          "        sum += p->val;",
          "        std::cout << p->val << \" \";",
          "    }",
          "    std::cout << \"(sum=\" << sum << \")\" << std::endl;",
          "    return 0;",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "cpp-stl-project",
      langGroup: "cpp",
      badge: "C++17 · 멀티파일 프로젝트 & STL",
      title: "가중치 그래프 최단 거리 탐색 (헤더/소스 분리)",
      description: "graph.hpp, graph.cpp, main.cpp 세 파일이 서로 호출되며 std::vector와 std::map 상태가 바뀌는 과정을 단계 실행과 호출 그래프로 동시에 봅니다.",
      entryPath: "/examples/cpp_stl_project/main.cpp",
      runMode: "plain-and-project",
      projectPath: "/examples/cpp_stl_project",
      files: {
        "/examples/cpp_stl_project/graph.hpp": [
          "#pragma once",
          "#include <map>",
          "#include <string>",
          "#include <vector>",
          "",
          "struct Edge { int to; int weight; };",
          "",
          "struct WeightedGraph {",
          "    std::vector<std::vector<Edge>> adj;",
          "    explicit WeightedGraph(int n);",
          "    void addEdge(int u, int v, int w);",
          "};",
          "",
          "std::map<std::string, int> shortestDistances(const WeightedGraph& g, int start);",
          "",
        ].join("\n"),
        "/examples/cpp_stl_project/graph.cpp": [
          "#include \"graph.hpp\"",
          "#include <utility>",
          "",
          "WeightedGraph::WeightedGraph(int n) : adj(n) {}",
          "",
          "void WeightedGraph::addEdge(int u, int v, int w) {",
          "    adj[u].push_back(Edge{v, w});",
          "}",
          "",
          "std::map<std::string, int> shortestDistances(const WeightedGraph& g, int start) {",
          "    const int INF = 1000000;",
          "    std::vector<int> dist(g.adj.size(), INF);",
          "    std::vector<bool> used(g.adj.size(), false);",
          "    dist[start] = 0;",
          "    for (size_t step = 0; step < g.adj.size(); ++step) {",
          "        int u = -1;",
          "        for (size_t i = 0; i < g.adj.size(); ++i) {",
          "            if (!used[i] && (u == -1 || dist[i] < dist[u])) u = static_cast<int>(i);",
          "        }",
          "        if (u == -1 || dist[u] == INF) break;",
          "        used[u] = true;",
          "        for (const auto& e : g.adj[u]) {",
          "            if (dist[u] + e.weight < dist[e.to]) {",
          "                dist[e.to] = dist[u] + e.weight;",
          "            }",
          "        }",
          "    }",
          "    std::map<std::string, int> summary;",
          "    for (size_t i = 0; i < dist.size(); ++i) summary[\"node_\" + std::to_string(i)] = dist[i];",
          "    return summary;",
          "}",
          "",
        ].join("\n"),
        "/examples/cpp_stl_project/main.cpp": [
          "#include \"graph.hpp\"",
          "#include <iostream>",
          "",
          "int main() {",
          "    WeightedGraph g(4);",
          "    g.addEdge(0, 1, 2);",
          "    g.addEdge(0, 2, 5);",
          "    g.addEdge(1, 2, 1);",
          "    g.addEdge(1, 3, 6);",
          "    g.addEdge(2, 3, 2);",
          "    auto res = shortestDistances(g, 0);",
          "    std::cout << \"dist(0->3)=\" << res[\"node_3\"] << std::endl;",
          "    return 0;",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "java-recursion-bst",
      langGroup: "java",
      badge: "Java 17 · 재귀 & 이진 탐색 트리",
      title: "BST 삽입과 재귀 구간 합 (반환값 추적)",
      description: "TreeNode 객체 참조가 트리로 연결되고 재귀 호출(rangeSum)이 깊어졌다가 반환값(returnValue)을 되돌려 합산하는 과정을 JDI로 봅니다.",
      entryPath: "/examples/java_recursion_bst/Main.java",
      runMode: "plain",
      projectPath: "/examples/java_recursion_bst",
      files: {
        "/examples/java_recursion_bst/Main.java": [
          "public class Main {",
          "    static class TreeNode {",
          "        int key;",
          "        TreeNode left, right;",
          "        TreeNode(int k) { key = k; }",
          "    }",
          "",
          "    static TreeNode insert(TreeNode root, int key) {",
          "        if (root == null) return new TreeNode(key);",
          "        if (key < root.key) root.left = insert(root.left, key);",
          "        else root.right = insert(root.right, key);",
          "        return root;",
          "    }",
          "",
          "    static int rangeSum(TreeNode node, int low, int high) {",
          "        if (node == null) return 0;",
          "        int sum = (node.key >= low && node.key <= high) ? node.key : 0;",
          "        if (node.key > low) sum += rangeSum(node.left, low, high);",
          "        if (node.key < high) sum += rangeSum(node.right, low, high);",
          "        return sum;",
          "    }",
          "",
          "    public static void main(String[] args) {",
          "        TreeNode root = null;",
          "        for (int k : new int[]{10, 5, 15, 3, 7}) {",
          "            root = insert(root, k);",
          "        }",
          "        int total = rangeSum(root, 5, 12);",
          "        System.out.println(\"rangeSum(5..12)=\" + total);",
          "    }",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "java-oop-project",
      langGroup: "java",
      badge: "Java 17 · 멀티파일 OOP & 컬렉션",
      title: "작업 스케줄러 객체 협력 (3개 클래스)",
      description: "Task, Scheduler, Main 클래스가 메서드를 호출하며 this 필드, ArrayList, HashMap 상태가 어떻게 변화하는지 JDI 추적으로 봅니다.",
      entryPath: "/examples/java_oop_project/Main.java",
      runMode: "plain-and-project",
      projectPath: "/examples/java_oop_project",
      files: {
        "/examples/java_oop_project/Task.java": [
          "public class Task {",
          "    String title;",
          "    int minutes;",
          "    boolean done;",
          "",
          "    public Task(String title, int minutes) {",
          "        this.title = title;",
          "        this.minutes = minutes;",
          "        this.done = false;",
          "    }",
          "",
          "    public int complete() {",
          "        this.done = true;",
          "        return this.minutes;",
          "    }",
          "}",
          "",
        ].join("\n"),
        "/examples/java_oop_project/Scheduler.java": [
          "import java.util.*;",
          "",
          "public class Scheduler {",
          "    List<Task> queue = new ArrayList<>();",
          "    Map<String, Integer> stats = new LinkedHashMap<>();",
          "",
          "    public void addTask(String name, int minutes) {",
          "        Task t = new Task(name, minutes);",
          "        queue.add(t);",
          "    }",
          "",
          "    public int runNext() {",
          "        if (queue.isEmpty()) return 0;",
          "        Task t = queue.remove(0);",
          "        int mins = t.complete();",
          "        stats.put(t.title, mins);",
          "        return mins;",
          "    }",
          "}",
          "",
        ].join("\n"),
        "/examples/java_oop_project/Main.java": [
          "public class Main {",
          "    public static void main(String[] args) {",
          "        Scheduler scheduler = new Scheduler();",
          "        scheduler.addTask(\"parse\", 4);",
          "        scheduler.addTask(\"compile\", 8);",
          "        int total = 0;",
          "        total += scheduler.runNext();",
          "        total += scheduler.runNext();",
          "        System.out.println(\"elapsed=\" + total);",
          "    }",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-linked-list",
      langGroup: "rust",
      badge: "Rust · Option<Box<Node>> 연결 리스트",
      title: "Box와 Option::take()로 연결 리스트 뒤집기",
      description: "Option<Box<Node>>로 이어진 힙 노드를 take()로 떼어 내 prev 쪽으로 다시 잇는 과정을, 노드와 화살표로 한 줄씩 봅니다. None은 빈 칸, Some(node)는 화살표로 그려집니다.",
      entryPath: "/examples/rust_linked_list/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_linked_list",
      files: {
        "/examples/rust_linked_list/main.rs": [
          "// Option<Box<Node>>로 만든 단일 연결 리스트: 앞에 넣기와 제자리 뒤집기",
          "#[derive(Debug)]",
          "struct Node {",
          "    val: i32,",
          "    next: Option<Box<Node>>,",
          "}",
          "",
          "fn push_front(head: Option<Box<Node>>, val: i32) -> Option<Box<Node>> {",
          "    Some(Box::new(Node { val, next: head }))",
          "}",
          "",
          "fn reverse(mut head: Option<Box<Node>>) -> Option<Box<Node>> {",
          "    let mut prev: Option<Box<Node>> = None;",
          "    while let Some(mut node) = head {",
          "        head = node.next.take();",
          "        node.next = prev;",
          "        prev = Some(node);",
          "    }",
          "    prev",
          "}",
          "",
          "fn main() {",
          "    let mut head = None;",
          "    for v in [10, 20, 30] {",
          "        head = push_front(head, v);",
          "    }",
          "    head = reverse(head);",
          "    let mut sum = 0;",
          "    let mut cur = &head;",
          "    while let Some(node) = cur {",
          "        sum += node.val;",
          "        print!(\"{} \", node.val);",
          "        cur = &node.next;",
          "    }",
          "    println!(\"(sum={})\", sum);",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-bst",
      langGroup: "rust",
      badge: "Rust · 재귀 BST & Vec",
      title: "이진 탐색 트리 재귀 삽입·중위 순회·구간 합",
      description: "match와 Option<Box<TreeNode>>로 만든 BST가 재귀 insert로 자라고, &mut Vec<i32>에 중위 순회 결과가 쌓이며, range_sum의 반환값이 호출 스택을 따라 돌아오는 모습을 봅니다.",
      entryPath: "/examples/rust_bst/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_bst",
      files: {
        "/examples/rust_bst/main.rs": [
          "// Option<Box<TreeNode>> 이진 탐색 트리: 재귀 삽입과 중위 순회, 재귀 구간 합의 반환값",
          "struct TreeNode {",
          "    key: i32,",
          "    left: Option<Box<TreeNode>>,",
          "    right: Option<Box<TreeNode>>,",
          "}",
          "",
          "fn insert(node: Option<Box<TreeNode>>, key: i32) -> Option<Box<TreeNode>> {",
          "    match node {",
          "        None => Some(Box::new(TreeNode { key, left: None, right: None })),",
          "        Some(mut n) => {",
          "            if key < n.key {",
          "                n.left = insert(n.left.take(), key);",
          "            } else {",
          "                n.right = insert(n.right.take(), key);",
          "            }",
          "            Some(n)",
          "        }",
          "    }",
          "}",
          "",
          "fn inorder(node: &Option<Box<TreeNode>>, out: &mut Vec<i32>) {",
          "    if let Some(n) = node {",
          "        inorder(&n.left, out);",
          "        out.push(n.key);",
          "        inorder(&n.right, out);",
          "    }",
          "}",
          "",
          "fn range_sum(node: &Option<Box<TreeNode>>, low: i32, high: i32) -> i32 {",
          "    let n = match node {",
          "        Some(n) => n,",
          "        None => return 0,",
          "    };",
          "    let mut sum = if n.key >= low && n.key <= high { n.key } else { 0 };",
          "    if n.key > low {",
          "        sum += range_sum(&n.left, low, high);",
          "    }",
          "    if n.key < high {",
          "        sum += range_sum(&n.right, low, high);",
          "    }",
          "    sum",
          "}",
          "",
          "fn main() {",
          "    let mut root = None;",
          "    for k in [10, 5, 15, 3, 7] {",
          "        root = insert(root, k);",
          "    }",
          "    let mut sorted = Vec::new();",
          "    inorder(&root, &mut sorted);",
          "    let total = range_sum(&root, 5, 12);",
          "    println!(\"inorder={:?} rangeSum(5..12)={}\", sorted, total);",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-rc-refcell",
      langGroup: "rust",
      badge: "Rust · Rc<RefCell<T>> & Weak",
      title: "공유 소유권 트리: Rc 참조 카운트와 Weak 부모",
      description: "Rc::clone으로 strong 카운트가 늘고, borrow_mut()로 RefCell 내부를 바꾸며, Weak 부모 참조가 같은 노드를 가리키는 모습을 힙 그림의 ×N 표시와 화살표로 확인합니다.",
      entryPath: "/examples/rust_rc_tree/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_rc_tree",
      files: {
        "/examples/rust_rc_tree/main.rs": [
          "// Rc<RefCell<…>> 공유 소유권과 Weak 부모 참조: 참조 카운트(strong)가 바뀌는 모습",
          "use std::cell::RefCell;",
          "use std::rc::{Rc, Weak};",
          "",
          "struct Folder {",
          "    name: String,",
          "    size: u32,",
          "    parent: Weak<RefCell<Folder>>,",
          "    children: Vec<Rc<RefCell<Folder>>>,",
          "}",
          "",
          "fn new_folder(name: &str, size: u32) -> Rc<RefCell<Folder>> {",
          "    Rc::new(RefCell::new(Folder { name: name.to_string(), size, parent: Weak::new(), children: Vec::new() }))",
          "}",
          "",
          "fn add_child(parent: &Rc<RefCell<Folder>>, child: Rc<RefCell<Folder>>) {",
          "    child.borrow_mut().parent = Rc::downgrade(parent);",
          "    parent.borrow_mut().children.push(child);",
          "}",
          "",
          "fn total_size(folder: &Rc<RefCell<Folder>>) -> u32 {",
          "    let node = folder.borrow();",
          "    let mut total = node.size;",
          "    for child in &node.children {",
          "        total += total_size(child);",
          "    }",
          "    total",
          "}",
          "",
          "fn main() {",
          "    let root = new_folder(\"root\", 1);",
          "    let src = new_folder(\"src\", 4);",
          "    let docs = new_folder(\"docs\", 2);",
          "    add_child(&root, Rc::clone(&src));",
          "    add_child(&root, Rc::clone(&docs));",
          "    add_child(&src, new_folder(\"lib\", 8));",
          "    let shared = Rc::clone(&src);",
          "    shared.borrow_mut().size += 1;",
          "    let total = total_size(&root);",
          "    let parent_name = src.borrow().parent.upgrade().map(|p| p.borrow().name.clone());",
          "    println!(\"total={} src.parent={:?} strong(src)={}\", total, parent_name, Rc::strong_count(&src));",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-bfs",
      langGroup: "rust",
      badge: "Rust · HashMap · VecDeque · HashSet",
      title: "표준 컬렉션으로 그래프 너비 우선 탐색",
      description: "HashMap<u32, Vec<u32>> 인접 리스트가 그래프 G = (V, E)로 그려지고, VecDeque 큐와 HashSet 방문 집합의 상태가 정점 색으로 함께 표시됩니다.",
      entryPath: "/examples/rust_bfs/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_bfs",
      files: {
        "/examples/rust_bfs/main.rs": [
          "// HashMap 인접 리스트 + VecDeque 큐 + HashSet 방문 집합으로 너비 우선 탐색(BFS)",
          "use std::collections::{HashMap, HashSet, VecDeque};",
          "",
          "fn bfs(graph: &HashMap<u32, Vec<u32>>, start: u32) -> Vec<u32> {",
          "    let mut visited = HashSet::new();",
          "    let mut queue = VecDeque::new();",
          "    let mut order = Vec::new();",
          "    visited.insert(start);",
          "    queue.push_back(start);",
          "    while let Some(u) = queue.pop_front() {",
          "        order.push(u);",
          "        for &v in &graph[&u] {",
          "            if visited.insert(v) {",
          "                queue.push_back(v);",
          "            }",
          "        }",
          "    }",
          "    order",
          "}",
          "",
          "fn main() {",
          "    let mut graph: HashMap<u32, Vec<u32>> = HashMap::new();",
          "    let edges = [(1, 2), (1, 3), (2, 4), (3, 4), (4, 5)];",
          "    for (a, b) in edges {",
          "        graph.entry(a).or_insert_with(Vec::new).push(b);",
          "        graph.entry(b).or_insert_with(Vec::new).push(a);",
          "    }",
          "    let order = bfs(&graph, 1);",
          "    println!(\"BFS order = {:?}\", order);",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-dijkstra",
      langGroup: "rust",
      badge: "Rust · BinaryHeap<Reverse<…>>",
      title: "BinaryHeap 최소 힙으로 다익스트라 최단 거리",
      description: "Vec<Vec<(usize, u32)>> 가중 인접 리스트와 BinaryHeap<Reverse<(거리, 정점)>> 우선순위 큐, dist 벡터가 갱신되는 과정을 그래프와 힙 트리로 봅니다.",
      entryPath: "/examples/rust_dijkstra/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_dijkstra",
      files: {
        "/examples/rust_dijkstra/main.rs": [
          "// BinaryHeap<Reverse<(거리, 정점)>> 최소 힙으로 다익스트라 최단 거리",
          "use std::cmp::Reverse;",
          "use std::collections::BinaryHeap;",
          "",
          "fn dijkstra(adj: &Vec<Vec<(usize, u32)>>, start: usize) -> Vec<u32> {",
          "    let mut dist = vec![u32::MAX; adj.len()];",
          "    let mut pq = BinaryHeap::new();",
          "    dist[start] = 0;",
          "    pq.push(Reverse((0, start)));",
          "    while let Some(Reverse((d, u))) = pq.pop() {",
          "        if d > dist[u] {",
          "            continue;",
          "        }",
          "        for &(v, w) in &adj[u] {",
          "            let nd = d + w;",
          "            if nd < dist[v] {",
          "                dist[v] = nd;",
          "                pq.push(Reverse((nd, v)));",
          "            }",
          "        }",
          "    }",
          "    dist",
          "}",
          "",
          "fn main() {",
          "    let mut adj = vec![Vec::new(); 4];",
          "    for &(u, v, w) in &[(0, 1, 2), (0, 2, 5), (1, 2, 1), (1, 3, 6), (2, 3, 2)] {",
          "        adj[u].push((v, w));",
          "    }",
          "    let dist = dijkstra(&adj, 0);",
          "    println!(\"dist = {:?}\", dist);",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-module-project",
      langGroup: "rust",
      badge: "Rust · mod 멀티파일 & BTreeMap",
      title: "모듈로 나눈 재고 관리 (struct · impl · Result)",
      description: "main.rs와 inventory.rs(mod inventory)가 &mut self 메서드를 호출하며 BTreeMap<String, u32> 재고와 Vec<String> 로그가 바뀌고, Result의 Ok/Err로 분기하는 과정을 파일을 넘나들며 따라갑니다.",
      entryPath: "/examples/rust_inventory_project/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_inventory_project",
      files: {
        "/examples/rust_inventory_project/inventory.rs": [
          "use std::collections::BTreeMap;",
          "",
          "pub struct Order {",
          "    pub item: String,",
          "    pub qty: u32,",
          "}",
          "",
          "impl Order {",
          "    pub fn new(item: &str, qty: u32) -> Order {",
          "        Order { item: item.to_string(), qty }",
          "    }",
          "}",
          "",
          "pub struct Inventory {",
          "    pub stock: BTreeMap<String, u32>,",
          "    pub log: Vec<String>,",
          "}",
          "",
          "impl Inventory {",
          "    pub fn new() -> Self {",
          "        Inventory { stock: BTreeMap::new(), log: Vec::new() }",
          "    }",
          "",
          "    pub fn restock(&mut self, item: &str, qty: u32) {",
          "        *self.stock.entry(item.to_string()).or_insert(0) += qty;",
          "        self.log.push(format!(\"+{} {}\", qty, item));",
          "    }",
          "",
          "    pub fn fulfill(&mut self, order: &Order) -> Result<u32, String> {",
          "        let have = self.stock.get(&order.item).copied().unwrap_or(0);",
          "        if have < order.qty {",
          "            return Err(format!(\"{} 재고 부족 ({} < {})\", order.item, have, order.qty));",
          "        }",
          "        let left = have - order.qty;",
          "        self.stock.insert(order.item.clone(), left);",
          "        self.log.push(format!(\"-{} {}\", order.qty, order.item));",
          "        Ok(left)",
          "    }",
          "}",
          "",
        ].join("\n"),
        "/examples/rust_inventory_project/main.rs": [
          "// mod로 나눈 멀티파일 프로젝트: 구조체 메서드(&self / &mut self)와 BTreeMap · Vec 상태 변화",
          "mod inventory;",
          "",
          "use inventory::{Inventory, Order};",
          "",
          "fn main() {",
          "    let mut inv = Inventory::new();",
          "    inv.restock(\"apple\", 5);",
          "    inv.restock(\"pear\", 2);",
          "    let orders = vec![Order::new(\"apple\", 3), Order::new(\"pear\", 4), Order::new(\"apple\", 1)];",
          "    let mut shipped = 0;",
          "    for order in &orders {",
          "        match inv.fulfill(order) {",
          "            Ok(left) => shipped += order.qty + left * 0,",
          "            Err(msg) => println!(\"보류: {}\", msg),",
          "        }",
          "    }",
          "    println!(\"shipped={} stock={:?}\", shipped, inv.stock);",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "rust-panic",
      langGroup: "rust",
      badge: "Rust · panic! 디버깅",
      title: "인덱스 범위 초과 panic이 난 줄과 그때의 변수 찾기",
      description: "디버그 빌드는 범위를 벗어난 인덱스와 정수 오버플로를 panic으로 잡습니다. 어느 줄에서 어떤 i, k 값으로 멈췄는지 마지막 단계의 스택과 변수로 확인합니다.",
      entryPath: "/examples/rust_panic/main.rs",
      runMode: "plain",
      projectPath: "/examples/rust_panic",
      files: {
        "/examples/rust_panic/main.rs": [
          "// 디버그 빌드의 panic!: 범위를 벗어난 인덱스가 어느 줄에서 프로그램을 멈추는지 확인",
          "fn moving_average(values: &[i32], window: usize) -> Vec<i32> {",
          "    let mut out = Vec::new();",
          "    let mut i = 0;",
          "    while i < values.len() {",
          "        let mut sum = 0;",
          "        for k in 0..window {",
          "            sum += values[i + k]; // 마지막 창에서 i + k가 길이를 넘습니다",
          "        }",
          "        out.push(sum / window as i32);",
          "        i += 1;",
          "    }",
          "    out",
          "}",
          "",
          "fn main() {",
          "    let data = vec![4, 8, 6, 2];",
          "    let avg = moving_average(&data, 2);",
          "    println!(\"{:?}\", avg);",
          "}",
          "",
        ].join("\n"),
      },
    },
    {
      id: "plot-2d",
      langGroup: "plot",
      badge: "좌표계 · 2D",
      title: "Desmos처럼 식을 바로 그리는 2차원 좌표계",
      description: "함수·음함수·부등식·극좌표·매개변수 곡선, 배열과 반복문, 조건부 함수를 .plot 파일에 쓰고 슬라이더로 값을 바꿔 보며 그래프가 변하는 모습을 관찰합니다.",
      entryPath: "/examples/graphs/tour_2d.plot",
      runMode: "plain",
      files: { "/examples/graphs/tour_2d.plot": window.QNBPlot?.TEMPLATE || "y = x^2\n" },
    },
    {
      id: "plot-3d",
      langGroup: "plot",
      badge: "좌표계 · 3D",
      title: "세 변수 관계식이 만드는 3차원 곡면",
      description: "x² + y² + z² = 9 같은 3변수 음함수, z = f(x, y) 곡면, 공간 곡선을 3차원 좌표계에 그리고 마우스로 돌려 봅니다.",
      entryPath: "/examples/graphs/tour_3d.plot",
      runMode: "plain",
      files: { "/examples/graphs/tour_3d.plot": window.QNBPlot?.TEMPLATE_3D || "z = x y\n" },
    },
    {
      id: "py-bfs-graph",
      langGroup: "python",
      badge: "Python · 그래프",
      title: "너비 우선 탐색(BFS)을 그래프 위에서",
      description: "인접 리스트 그래프에서 visited·queue·현재 정점(node)이 바뀌며 탐색 트리가 자라는 과정을 '그래프' 보기로 한 단계씩 봅니다.",
      entryPath: "/examples/python_bfs_graph.py",
      runMode: "plain",
      files: { "/examples/python_bfs_graph.py": [
          "from collections import deque",
          "",
          "# 무방향 그래프 (인접 리스트) — 오른쪽 '구조 시각화'의 그래프 보기에서 탐색 과정을 봅니다.",
          "graph = {",
          "    \"A\": [\"B\", \"C\"],",
          "    \"B\": [\"A\", \"D\", \"E\"],",
          "    \"C\": [\"A\", \"F\"],",
          "    \"D\": [\"B\"],",
          "    \"E\": [\"B\", \"F\"],",
          "    \"F\": [\"C\", \"E\"],",
          "}",
          "",
          "def bfs(start):",
          "    visited = {start}",
          "    queue = deque([start])",
          "    parent = {start: None}",
          "    order = []",
          "    while queue:",
          "        node = queue.popleft()",
          "        order.append(node)",
          "        for nb in graph[node]:",
          "            if nb not in visited:",
          "                visited.add(nb)",
          "                parent[nb] = node",
          "                queue.append(nb)",
          "    return order",
          "",
          "print(bfs(\"A\"))",
          "",
        ].join("\n") },
    },
    {
      id: "py-dijkstra-graph",
      langGroup: "python",
      badge: "Python · 가중 그래프",
      title: "다익스트라 최단 경로와 가중 그래프",
      description: "가중 그래프 G = (V, E, w)에서 dist 값이 줄어들고 prev 간선이 최단 경로 트리를 이루는 과정을 '그래프' 보기로 봅니다.",
      entryPath: "/examples/python_dijkstra.py",
      runMode: "plain",
      files: { "/examples/python_dijkstra.py": [
          "import heapq",
          "",
          "# 가중 그래프 G = (V, E, w) (dict of dict) — '그래프' 보기에서 간선에 w(e), 정점 아래에 dist가 표시됩니다.",
          "graph = {",
          "    \"서울\": {\"대전\": 2, \"강릉\": 3},",
          "    \"대전\": {\"서울\": 2, \"대구\": 2, \"광주\": 3},",
          "    \"강릉\": {\"서울\": 3, \"대구\": 4},",
          "    \"대구\": {\"대전\": 2, \"강릉\": 4, \"부산\": 1},",
          "    \"광주\": {\"대전\": 3, \"부산\": 4},",
          "    \"부산\": {\"대구\": 1, \"광주\": 4},",
          "}",
          "",
          "def dijkstra(src):",
          "    dist = {v: float(\"inf\") for v in graph}",
          "    dist[src] = 0",
          "    prev = {}",
          "    pq = [(0, src)]",
          "    done = set()",
          "    while pq:",
          "        d, u = heapq.heappop(pq)",
          "        if u in done:",
          "            continue",
          "        done.add(u)",
          "        for v, w in graph[u].items():",
          "            if d + w < dist[v]:",
          "                dist[v] = d + w",
          "                prev[v] = u",
          "                heapq.heappush(pq, (dist[v], v))",
          "    return dist",
          "",
          "print(dijkstra(\"서울\"))",
          "",
        ].join("\n") },
    },
    {
      id: "py-linked-tree",
      langGroup: "python",
      badge: "Python · 자료구조",
      title: "연결 리스트와 이진 탐색 트리의 포인터",
      description: "노드가 만들어지고 next·left·right 포인터가 이어지는 모습을 '자료구조' 보기의 상자와 화살표로 봅니다.",
      entryPath: "/examples/python_linked_tree.py",
      runMode: "plain",
      files: { "/examples/python_linked_tree.py": [
          "# 연결 리스트와 이진 탐색 트리 — '자료구조' 보기에서 포인터가 이어지는 모습을 봅니다.",
          "class ListNode:",
          "    def __init__(self, val, next=None):",
          "        self.val = val",
          "        self.next = next",
          "",
          "class TreeNode:",
          "    def __init__(self, val):",
          "        self.val = val",
          "        self.left = None",
          "        self.right = None",
          "",
          "def insert(root, val):",
          "    if root is None:",
          "        return TreeNode(val)",
          "    if val < root.val:",
          "        root.left = insert(root.left, val)",
          "    else:",
          "        root.right = insert(root.right, val)",
          "    return root",
          "",
          "head = None",
          "for v in [4, 3, 2, 1]:",
          "    head = ListNode(v, head)",
          "",
          "root = None",
          "for v in [8, 3, 10, 1, 6, 14, 4]:",
          "    root = insert(root, v)",
          "",
          "grid = [[0, 1, 0], [1, 0, 1], [0, 1, 0]]",
          "print(head.val, root.val)",
          "",
        ].join("\n") },
    },
  ];

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function setStudioVisible(visible) {
    studioOpen = Boolean(visible);
    const split = $("workbench-split");
    if (split) split.classList.toggle("viz-collapsed", !studioOpen);
    const toggle = $("viz-toggle");
    if (toggle) toggle.setAttribute("aria-pressed", String(studioOpen));
    if (studioOpen && activePane === "project") {
      setTimeout(() => projectGraph?.fit(), 30);
    }
  }

  function switchPane(pane) {
    activePane = pane;
    if (!studioOpen) setStudioVisible(true);
    for (const key of ["lean", "python", "category", "project", "branch", "plot", "orch"]) {
      $("viz-tab-" + key)?.classList.toggle("active", key === pane);
      $("viz-tab-" + key)?.setAttribute("aria-selected", String(key === pane));
      const box = $("viz-pane-" + key);
      if (box) box.hidden = key !== pane;
    }
    if (pane === "category" && catViz) {
      setTimeout(() => drawCategoryCanvas(), 20);
    }
    if (pane === "plot") setTimeout(() => window.QNBPlot?.redraw(), 20);
    if (pane === "orch") setTimeout(() => window.QNBOrch?.redraw(), 20);
    if (pane === "branch") window.QNBBranch?.shown();
    else window.QNBBranch?.hidden();
    if (pane === "python") setTimeout(() => structView?.draw(), 20);
    if (pane === "project") {
      if (!projectData) analyzeProject();
      else setTimeout(() => projectGraph?.fit(), 20);
    }
  }

  function stopCatPlay() {
    if (catTimer) {
      clearInterval(catTimer);
      catTimer = null;
    }
    const btn = $("viz-cat-play");
    if (btn) btn.textContent = "▶ 자동재생";
  }

  function stopLeanPlay() {
    if (leanTimer) {
      clearInterval(leanTimer);
      leanTimer = null;
    }
    const btn = $("viz-lean-play");
    if (btn) btn.textContent = "▶ 자동재생";
  }

  function stopPyPlay() {
    if (pyTimer) {
      clearInterval(pyTimer);
      pyTimer = null;
    }
    const btn = $("viz-py-play");
    if (btn) btn.textContent = "▶ 자동재생";
  }

  function stopFlowPlay() {
    if (flowTimer) {
      clearInterval(flowTimer);
      flowTimer = null;
    }
    const btn = $("viz-proj-play");
    if (btn) btn.textContent = "▶ 흐름 재생";
  }

  function renderLeanPipeline(pipeline) {
    const box = $("viz-lean-pipeline");
    box.replaceChildren(...(pipeline || []).map((stage) => {
      const card = el("div", undefined, "viz-pipe-stage status-" + stage.status);
      const badge = stage.status === "ok" ? "✓" : stage.status === "error" ? "✕" : "·";
      card.append(
        el("span", badge + " " + stage.label, "viz-pipe-title"),
        el("small", stage.detail || "", "viz-pipe-detail"),
      );
      return card;
    }));
  }

  function renderGoalCard(goal, prevGoal, badgeText, badgeKind) {
    const card = el("div", undefined, "viz-goal-card");
    const head = el("div", undefined, "viz-goal-head");
    head.append(el("span", badgeText, "viz-goal-badge " + badgeKind));
    if (goal.case) head.append(el("span", "case " + goal.case, "viz-case-pill"));
    card.append(head);

    const prevNames = new Set((prevGoal?.hypotheses || []).map((h) => h.name).filter(Boolean));
    if (goal.hypotheses?.length) {
      const hyps = el("div", undefined, "viz-hyps");
      for (const hyp of goal.hypotheses) {
        const isNew = hyp.name && !prevNames.has(hyp.name);
        const row = el("div", undefined, "viz-hyp-row" + (isNew ? " added" : ""));
        row.append(
          el("span", hyp.name || "_", "viz-hyp-name"),
          el("span", ":", "viz-hyp-sep"),
          el("code", hyp.type, "viz-hyp-type"),
        );
        if (isNew) row.append(el("span", "NEW", "viz-new-tag"));
        hyps.append(row);
      }
      card.append(hyps);
    }

    const target = el("div", undefined, "viz-goal-target");
    target.append(el("span", "⊢", "viz-turnstile"), el("code", goal.target || "—"));
    card.append(target);
    return card;
  }

  function renderPropCalcCard(box, comp) {
    if (!box) return;
    if (!comp) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    box.hidden = false;
    const head = el("div", undefined, "viz-calc-head");
    head.append(
      el("span", "🧮 명제 계산 · 변환", "viz-calc-title"),
      el("span", comp.operation || "변환", "viz-calc-op"),
    );

    const diffWrap = el("div", undefined, "viz-calc-diff");
    const makeRow = (tag, cls, prefix, highlight, suffix, fallback) => {
      const row = el("div", undefined, "viz-calc-row " + cls);
      row.append(el("span", tag, "viz-calc-row-tag"));
      const expr = el("code", undefined, "viz-calc-expr");
      if (highlight) {
        if (prefix) expr.append(document.createTextNode(prefix));
        const mark = el(cls === "is-before" ? "del" : "ins", highlight, cls === "is-before" ? "viz-calc-redex" : "viz-calc-contract");
        expr.append(mark);
        if (suffix) expr.append(document.createTextNode(suffix));
      } else {
        expr.textContent = fallback || "—";
      }
      row.append(expr);
      return row;
    };
    if (comp.before || comp.after) {
      diffWrap.append(
        makeRow("전", "is-before", comp.prefix, comp.redex, comp.suffix, comp.before),
        makeRow("후", "is-after", comp.prefix, comp.contractum, comp.suffix, comp.after),
      );
    }

    const children = [head];
    if (comp.before || comp.after) children.push(diffWrap);

    if (Array.isArray(comp.rules) && comp.rules.length) {
      const rulesBox = el("div", undefined, "viz-calc-rules");
      for (const r of comp.rules) {
        const chip = el("div", undefined, "viz-calc-rule");
        chip.append(el("span", r.name, "viz-calc-rule-name"));
        if (r.signature) chip.append(el("code", r.signature, "viz-calc-rule-sig"));
        rulesBox.append(chip);
      }
      children.push(rulesBox);
    }
    if (comp.summary) {
      children.push(el("p", comp.summary, "viz-calc-summary"));
    }
    box.replaceChildren(...children);
  }

  function renderLeanStep(idx, options = {}) {
    if (!leanViz || !leanViz.steps?.length) return;
    const { scroll = true } = options;
    leanStepIdx = Math.max(0, Math.min(leanViz.steps.length - 1, idx));
    const step = leanViz.steps[leanStepIdx];
    $("viz-lean-slider").value = String(leanStepIdx);
    $("viz-lean-counter").textContent = `${leanStepIdx + 1} / ${leanViz.steps.length}`;
    $("viz-lean-first").disabled = leanStepIdx === 0;
    $("viz-lean-prev").disabled = leanStepIdx === 0;
    $("viz-lean-next").disabled = leanStepIdx === leanViz.steps.length - 1;
    $("viz-lean-last").disabled = leanStepIdx === leanViz.steps.length - 1;

    const kind = step.status === "solved" ? "solved" : leanViz.ok ? "lean" : "error";
    host?.highlightLine(leanContext.path, leanContext.cell, step.line, kind, scroll);

    const stepBox = $("viz-lean-step-box");
    const statusLabel = step.status === "solved"
      ? "✓ 목표 해결"
      : step.status === "open"
        ? `남은 목표 ${step.goalsAfter.length}개`
        : "선언 / 정의";
    stepBox.replaceChildren(
      (() => {
        const top = el("div", undefined, "viz-explain-top");
        top.append(
          el("span", `${step.line}행 · ${step.tactic || "선언"}`, "viz-step-pill"),
          el("span", statusLabel, "viz-step-state status-" + step.status),
        );
        return top;
      })(),
      el("pre", step.code.trim() || step.code, "viz-step-code"),
      el("p", step.hint, "viz-step-hint"),
    );

    renderPropCalcCard($("viz-lean-calc"), step.computation);

    const goalsBox = $("viz-lean-goals");
    const nodes = [];
    if (step.goalsBefore?.length) {
      nodes.push(el("h4", "적용 전 상태 (Before)", "viz-subhead"));
      nodes.push(renderGoalCard(step.goalsBefore[0], null, "이전 목표", "before"));
    }
    if (step.status === "solved") {
      const done = el("div", undefined, "viz-solved-banner");
      done.append(el("strong", "✓ 목표 증명 완료 (no goals)"), el("span", "이 줄의 전술이 현재 하위 목표를 완전히 닫았습니다."));
      nodes.push(done);
    } else if (step.goalsAfter?.length) {
      nodes.push(el("h4", `적용 후 상태 (After · ${step.goalsAfter.length}개 목표)`, "viz-subhead"));
      step.goalsAfter.forEach((goal, gIdx) => {
        nodes.push(renderGoalCard(
          goal,
          gIdx === 0 ? step.goalsBefore?.[0] : null,
          gIdx === 0 ? "현재 목표" : `하위 목표 ${gIdx + 1}`,
          "after",
        ));
      });
    } else if (!step.goalsBefore?.length) {
      nodes.push(el("p", "선언 헤더 또는 정의 줄입니다. 전술 줄을 선택하면 가정과 목표 변화를 볼 수 있습니다.", "viz-muted-note"));
    }
    goalsBox.replaceChildren(...nodes);
    document.dispatchEvent(new CustomEvent("qnb:viz-step", { detail: { kind: "lean4", index: leanStepIdx, step: leanViz?.steps?.[leanStepIdx], viz: leanViz } }));
  }

  function renderInference(node) {
    const inference = el("div", undefined, "viz-inference");
    const premises = node.premises || [];
    if (premises.length) {
      const branch = el("div", undefined, "viz-inference-premises");
      branch.append(...premises.map(renderInference));
      inference.append(branch);
    }
    const ruleName = { hyp: "가정", ref: "참조", term: "항" }[node.rule] || node.rule;
    const separator = el("div", undefined, "viz-inference-separator");
    const label = el("span", node.binder ? `${ruleName} [${node.binder}]` : ruleName);
    label.title = node.constant || (node.rule === "⋯" ? "표시 한도를 초과한 하위 증명" : "");
    separator.append(el("span", undefined, "viz-inference-line"), label);
    const judgment = el("div", undefined, "viz-inference-judgment");
    const text = premises.length ? node.type : `${node.term} : ${node.type}`;
    judgment.append(el("code", text));
    judgment.title = `${node.term} : ${node.type}`;
    inference.append(separator, judgment);
    return inference;
  }

  function renderLeanDerivations(viz) {
    const box = $("viz-lean-derivations");
    box.replaceChildren();
    const proofs = viz.derivations || [];
    box.hidden = !proofs.length;
    if (!proofs.length) return;

    const selector = el("select");
    selector.setAttribute("aria-label", "자연 연역으로 볼 증명");
    for (const [index, proof] of proofs.entries()) {
      const option = el("option", `${proof.name} · ${proof.line}행`);
      option.value = String(index);
      selector.append(option);
    }
    const viewport = el("div", undefined, "viz-derivation-viewport");
    viewport.tabIndex = 0;
    viewport.setAttribute("role", "region");
    viewport.setAttribute("aria-label", "자연 연역 추론 트리");
    const render = () => {
      viewport.replaceChildren(renderInference(proofs[Number(selector.value)].tree));
      viewport.scrollTop = viewport.scrollHeight;
      viewport.scrollLeft = (viewport.scrollWidth - viewport.clientWidth) / 2;
    };
    selector.onchange = render;
    box.append(el("h4", "자연 연역", "viz-subhead"), selector, viewport);
    render();
  }

  function renderLeanViz(viz, context = {}) {
    stopLeanPlay();
    leanViz = viz;
    leanContext = context;
    switchPane("lean");

    const hasSteps = Boolean(viz?.steps?.length);
    $("viz-lean-empty").hidden = Boolean(viz);
    $("viz-lean-content").hidden = !viz;
    if (!viz) return;

    renderLeanPipeline(viz.pipeline);
    renderLeanDerivations(viz);
    const slider = $("viz-lean-slider");
    slider.max = String(Math.max(0, (viz.steps?.length || 1) - 1));
    slider.disabled = !hasSteps;

    if (hasSteps) {
      const firstTactic = viz.steps.findIndex((s) => s.status !== "decl");
      renderLeanStep(firstTactic >= 0 ? firstTactic : 0);
    } else {
      $("viz-lean-counter").textContent = "0 / 0";
      $("viz-lean-step-box").replaceChildren(el("p", viz.output || "표시할 증명 단계가 없습니다.", "viz-step-hint"));
      $("viz-lean-goals").replaceChildren();
    }

    const declsBox = $("viz-lean-decls");
    if (viz.declarations?.length) {
      const headBar = el("div", undefined, "viz-mini-dag-bar");
      headBar.append(el("h4", "검증된 선언 & 정리 의존성"));
      if (host?.openProofTree) {
        const treeBtn = el("button", "증명 트리 DAG에서 탐색 →", "quiet");
        treeBtn.type = "button";
        treeBtn.onclick = () => host.openProofTree(viz.declarations[0]?.name);
        headBar.append(treeBtn);
      }
      const list = el("div", undefined, "viz-decl-list");
      for (const decl of viz.declarations) {
        const card = el("div", undefined, "viz-decl-card");
        const row = el("div", undefined, "viz-decl-head");
        row.append(
          el("span", decl.kind, "viz-decl-kind kind-" + decl.kind),
          el("strong", decl.name),
          el("span", `${decl.line}행`, "viz-decl-line"),
        );
        card.append(row);
        if (decl.dependencies?.length || decl.axioms?.length) {
          const deps = [
            ...decl.dependencies.map((d) => `→ ${d}`),
            ...decl.axioms.map((a) => `공리: ${a}`),
          ];
          card.append(el("div", deps.join(" · "), "viz-decl-deps"));
        }
        card.onclick = () => {
          const stepIndex = leanViz.steps.findIndex((s) => s.line >= decl.line);
          if (stepIndex >= 0) renderLeanStep(stepIndex);
        };
        list.append(card);
      }

      // Build inline mini dependency DAG from current Lean snippet declarations
      const declNames = new Set(viz.declarations.map((d) => d.name));
      const miniNodes = [];
      const seenNodes = new Set();
      const miniEdges = [];
      for (const d of viz.declarations) {
        if (!seenNodes.has(d.name)) {
          seenNodes.add(d.name);
          miniNodes.push({ id: d.name, name: d.name, kind: d.kind, depth: 0 });
        }
        for (const dep of d.dependencies || []) {
          if (!seenNodes.has(dep)) {
            seenNodes.add(dep);
            miniNodes.push({ id: dep, name: dep, kind: declNames.has(dep) ? "theorem" : "external", depth: 1 });
          }
          miniEdges.push({ from: d.name, to: dep });
        }
        for (const ax of d.axioms || []) {
          const axId = "axiom:" + ax;
          if (!seenNodes.has(axId)) {
            seenNodes.add(axId);
            miniNodes.push({ id: axId, name: ax, kind: "axiom", depth: 2 });
          }
          miniEdges.push({ from: d.name, to: axId });
        }
      }

      const nodes = [headBar, list];
      if (miniNodes.length > 0) {
        const wrap = el("div", undefined, "viz-mini-dag-wrap");
        const miniCanvas = document.createElement("canvas");
        miniCanvas.setAttribute("aria-label", "선언 의존성 미니 그래프");
        wrap.append(miniCanvas);
        nodes.push(wrap);
        setTimeout(() => {
          if (!wrap.isConnected) return;
          const mg = new QNBGraph.ProofGraph(miniCanvas, (id) => {
            const match = viz.declarations.find((d) => d.name === id);
            if (match) {
              const stepIndex = leanViz.steps.findIndex((s) => s.line >= match.line);
              if (stepIndex >= 0) renderLeanStep(stepIndex);
            }
          });
          mg.render({ root: viz.declarations[viz.declarations.length - 1].name, nodes: miniNodes, edges: miniEdges }, null);
        }, 20);
      }
      declsBox.replaceChildren(...nodes);
    } else {
      declsBox.replaceChildren();
    }
  }

  function formatValueSummary(val, heap) {
    if (!val) return "None";
    if (val.kind === "prim") return val.type === "str" ? JSON.stringify(val.value) : String(val.value);
    if (val.kind === "repr") return val.text;
    if (val.kind === "ref") {
      const obj = heap?.[val.id];
      return obj ? `${obj.type}#${val.id.replace("obj_", "")} (${obj.length})` : `#${val.id}`;
    }
    return String(val);
  }

  function renderValuePill(val, heap) {
    if (!val) return el("code", "None", "viz-val-prim");
    if (val.kind === "ref") {
      const obj = heap?.[val.id];
      const prefix = val.ptr ? "ptr → " : "";
      const badge = el("button", `${prefix}${obj ? obj.type : "obj"} #${val.id.replace("obj_", "")}`, "viz-ref-badge" + (val.ptr ? " is-ptr" : ""));
      badge.type = "button";
      badge.title = "클릭하여 힙 객체 카드 강조";
      badge.onclick = () => focusHeapObject(val.id);
      return badge;
    }
    if (val.kind === "prim") {
      const txt = val.type === "str" ? JSON.stringify(val.value) : String(val.value);
      return el("code", txt, "viz-val-prim type-" + val.type);
    }
    return el("code", val.text || "", "viz-val-prim");
  }

  function focusHeapObject(objId) {
    const card = $("viz-py-heap")?.querySelector(`[data-obj-id="${objId}"]`);
    if (!card) return;
    card.classList.remove("flash-target");
    void card.offsetWidth;
    card.classList.add("flash-target");
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function renderCodePipeline(viz) {
    const langBar = $("viz-py-lang-bar");
    const pipeBox = $("viz-py-pipeline");
    const kind = viz?.kind || "python";
    const meta = {
      cpp: { badge: "C++17 · GDB 한 줄 추적", info: "g++ -g -O0" },
      java: { badge: "Java 17 · JDI 한 줄 추적", info: "javac -g" },
      rust: { badge: "Rust · GDB 한 줄 추적", info: "rustc -g (debug assertions)" },
      python: { badge: "Python 3.12 · sys.settrace", info: "실시간 추적" },
    }[kind] || { badge: kind, info: "" };
    if (langBar) {
      langBar.replaceChildren(
        el("span", meta.badge, "viz-lang-badge lang-" + kind),
        el("span", `${viz.primaryFile || ""} · ${viz.totalSteps ?? (viz.steps?.length || 0)}단계`, "viz-lang-meta"),
      );
    }
    if (pipeBox) {
      const stages = Array.isArray(viz?.pipeline) ? viz.pipeline : [];
      pipeBox.replaceChildren(...stages.map((stage) => {
        const card = el("div", undefined, "viz-pipe-stage status-" + stage.status);
        const icon = stage.status === "ok" ? "✓" : stage.status === "error" ? "✕" : "·";
        card.append(
          el("span", icon + " " + stage.label, "viz-pipe-title"),
          el("small", stage.detail || "", "viz-pipe-detail"),
        );
        return card;
      }));
    }
    const errBox = $("viz-py-compile-errors");
    if (errBox) {
      const errs = Array.isArray(viz?.compileErrors) ? viz.compileErrors : [];
      errBox.hidden = errs.length === 0;
      errBox.replaceChildren(...errs.map((err) => {
        const btn = el("button", undefined, "viz-compile-err-btn");
        btn.type = "button";
        const loc = `${err.file}:${err.line}${err.column ? ":" + err.column : ""}`;
        btn.append(el("strong", loc), el("span", err.message));
        btn.onclick = () => host?.openAndJump(err.file, err.line);
        return btn;
      }));
    }
  }

  function renderLineVisits(step) {
    const bar = $("viz-py-line-bar");
    if (!bar) return;
    if (!pyViz?.steps?.length || !step?.line) {
      bar.hidden = true;
      return;
    }
    const norm = (p) => (p || "").startsWith("/") ? p : "/" + (p || "");
    const targetFile = norm(step.file || pyContext.path || pyViz.primaryFile);
    const visits = [];
    pyViz.steps.forEach((s, i) => {
      if (s.line === step.line && norm(s.file || pyViz.primaryFile) === targetFile) visits.push(i);
    });
    if (visits.length <= 1) {
      bar.hidden = true;
      return;
    }
    const pos = visits.indexOf(step.index);
    bar.hidden = false;
    const prevBtn = el("button", "◀ 이전 회차", "quiet");
    prevBtn.type = "button";
    prevBtn.disabled = pos <= 0;
    prevBtn.onclick = () => { stopPyPlay(); if (pos > 0) renderPyStep(visits[pos - 1]); };
    const nextBtn = el("button", "다음 회차 ▶", "quiet");
    nextBtn.type = "button";
    nextBtn.disabled = pos < 0 || pos >= visits.length - 1;
    nextBtn.onclick = () => { stopPyPlay(); if (pos >= 0 && pos < visits.length - 1) renderPyStep(visits[pos + 1]); };
    bar.replaceChildren(
      el("span", `${step.line}행 실행 회차 (${pos + 1} / ${visits.length}회)`, "viz-line-visits-label"),
      prevBtn,
      nextBtn,
    );
  }

  function renderPyStep(idx, options = {}) {
    if (!pyViz || !pyViz.steps?.length) return;
    const { scroll = true } = options;
    pyStepIdx = Math.max(0, Math.min(pyViz.steps.length - 1, idx));
    const step = pyViz.steps[pyStepIdx];
    const prevStep = pyStepIdx > 0 ? pyViz.steps[pyStepIdx - 1] : null;

    $("viz-py-slider").value = String(pyStepIdx);
    $("viz-py-counter").textContent = `${pyStepIdx + 1} / ${pyViz.steps.length}`;
    $("viz-py-first").disabled = pyStepIdx === 0;
    $("viz-py-prev").disabled = pyStepIdx === 0;
    $("viz-py-next").disabled = pyStepIdx === pyViz.steps.length - 1;
    $("viz-py-last").disabled = pyStepIdx === pyViz.steps.length - 1;

    const kind = step.error ? "error" : step.event === "return" ? "solved" : "active";
    host?.highlightLine(step.file || pyContext.path, pyContext.cell, step.line, kind, scroll);
    renderLineVisits(step);

    const explainBox = $("viz-py-explain");
    const top = el("div", undefined, "viz-explain-top");
    top.append(
      el("span", `${step.file} : ${step.line}행 · ${step.func}`, "viz-step-pill"),
      el("span", step.event.toUpperCase(), "viz-step-state event-" + step.event),
    );
    if (step.returnValue !== null && step.returnValue !== undefined && step.returnValue !== "") {
      top.append(el("span", `반환값: ${step.returnValue}`, "viz-return-pill"));
    }
    const explainChildren = [top];
    if (pyViz.entry?.label) {
      const entry = el("div", undefined, "viz-entry-call");
      entry.append(el("span", "함수 디버깅", "viz-entry-tag"), el("code", pyViz.entry.label));
      explainChildren.push(entry);
    }
    if (step.code) explainChildren.push(el("pre", step.code, "viz-step-code"));
    explainChildren.push(el("p", step.explain, "viz-step-hint" + (step.error ? " error" : "")));
    if (Array.isArray(step.changes) && step.changes.length) {
      const chips = el("div", undefined, "viz-delta-chips");
      for (const ch of step.changes) {
        chips.append(el("span", ch.label, "viz-delta-chip kind-" + (ch.kind || "update")));
      }
      explainChildren.push(chips);
    }
    if (pyViz.truncatedSteps && pyStepIdx === pyViz.steps.length - 1) {
      explainChildren.push(el("small", `※ ${pyViz.maxSteps || 300}단계를 초과해 이후 추적은 생략되었습니다.`, "viz-muted-note"));
    }
    explainBox.replaceChildren(...explainChildren);

    const prevFrameMap = new Map();
    if (prevStep?.stack) {
      for (const f of prevStep.stack) {
        prevFrameMap.set(`${f.file}:${f.func}`, f.locals || {});
      }
    }

    const stackBox = $("viz-py-stack");
    const frames = [...(step.stack || [])].reverse();
    if (!frames.length) {
      stackBox.replaceChildren(el("p", "활성 스택 프레임이 없습니다.", "viz-muted-note"));
    } else {
      stackBox.replaceChildren(...frames.map((frame, i) => {
        const card = el("div", undefined, "viz-frame-card" + (i === 0 ? " top-frame" : ""));
        const fhead = el("div", undefined, "viz-frame-head");
        fhead.append(
          el("strong", frame.func === "<module>" ? "전역 (module)" : frame.func + "()"),
          el("span", `${frame.file}:${frame.line}`, "viz-frame-loc"),
        );
        card.append(fhead);

        const prevLocals = prevFrameMap.get(`${frame.file}:${frame.func}`) || {};
        const entries = Object.entries(frame.locals || {});
        if (!entries.length) {
          card.append(el("p", "지역 변수 없음", "viz-muted-note"));
        } else {
          const table = el("div", undefined, "viz-vars");
          for (const [k, v] of entries) {
            const prevVal = prevLocals[k];
            const prevTxt = prevVal ? formatValueSummary(prevVal, prevStep?.heap) : null;
            const curTxt = formatValueSummary(v, step.heap);
            const changed = prevTxt !== curTxt;
            const own = frame.ownState?.[k];
            const row = el("div", undefined, "viz-var-row" + (changed ? " changed" : "") + (own?.state === "moved" ? " moved" : ""));
            row.append(el("span", k, "viz-var-name"));
            const valWrap = el("div", undefined, "viz-var-val");
            if (own) valWrap.append(renderOwnBadge(own));
            valWrap.append(renderValuePill(v, step.heap));
            if (changed && prevTxt !== null) {
              valWrap.append(el("span", `← ${prevTxt}`, "viz-var-diff"));
            }
            row.append(valWrap);
            table.append(row);
          }
          card.append(table);
        }
        return card;
      }));
    }

    const heapBox = $("viz-py-heap");
    const heapEntries = Object.values(step.heap || {});
    if (!heapEntries.length) {
      heapBox.replaceChildren(el("p", "현재 참조 중인 컨테이너·배열·객체가 없습니다.", "viz-muted-note"));
    } else {
      heapBox.replaceChildren(...heapEntries.map((obj) => {
        const card = el("div", undefined, "viz-heap-card");
        card.dataset.objId = obj.id;
        const hhead = el("div", undefined, "viz-heap-head");
        hhead.append(
          el("span", "#" + obj.id.replace("obj_", ""), "viz-ref-badge"),
          el("strong", `${obj.type} (${obj.length})`),
        );
        if (obj.addr) hhead.append(el("span", obj.addr, "viz-heap-addr"));
        card.append(hhead);

        if (Array.isArray(obj.items)) {
          const row = el("div", undefined, "viz-array-boxes");
          obj.items.forEach((item, idx) => {
            const cell = el("div", undefined, "viz-array-cell");
            if (obj.type !== "set") cell.append(el("span", String(idx), "viz-array-idx"));
            cell.append(renderValuePill(item, step.heap));
            row.append(cell);
          });
          if (obj.truncated) row.append(el("span", "…", "viz-muted-note"));
          card.append(row);
        } else if (Array.isArray(obj.fields)) {
          const grid = el("div", undefined, "viz-kv-grid");
          for (const [fk, fv] of obj.fields) {
            const row = el("div", undefined, "viz-kv-row");
            row.append(el("span", fk, "viz-kv-key"), renderValuePill(fv, step.heap));
            grid.append(row);
          }
          if (obj.truncated) grid.append(el("span", "…", "viz-muted-note"));
          card.append(grid);
        }
        return card;
      }));
    }

    $("viz-py-stdout").textContent = step.stdout || "(아직 출력 없음)";
    renderOwnership(step);
    renderStruct();
    document.dispatchEvent(new CustomEvent("qnb:viz-step", { detail: { kind: pyViz.kind, index: pyStepIdx, step: pyViz?.steps?.[pyStepIdx], viz: pyViz } }));
  }

  /* Rust ownership of one variable at this step: owner of a heap value, moved out (to where),
   * borrowing (& / &mut, from what) or sharing an Rc / Arc. */
  function renderOwnBadge(own) {
    const alloc = own.alloc ? ` · A${own.alloc}` : "";
    let text = "소유" + alloc;
    let title = "이 변수가 값을 소유합니다. 스코프가 끝나면 해제(drop)됩니다.";
    if (own.state === "moved") {
      text = own.to ? `이동됨 → ${own.to}` : "이동됨";
      title = "값의 소유권이 다른 곳으로 옮겨 갔습니다. 이 변수는 더 이상 쓸 수 없습니다 (메모리에 남은 값은 이전 내용입니다).";
    } else if (own.state === "borrow" || own.state === "mutborrow") {
      const sym = own.state === "mutborrow" ? "&mut" : "&";
      text = own.of ? `${sym} ${own.of}` : `${sym} 빌림`;
      title = own.state === "mutborrow"
        ? "가변 참조: 빌려 온 값을 바꿀 수 있고, 빌리는 동안 다른 참조는 만들 수 없습니다."
        : "불변 참조: 값을 읽기만 하고 소유하지 않습니다.";
    } else if (own.state === "shared") {
      text = `Rc 공유${own.strong ? " ×" + own.strong : ""}${alloc}`;
      title = "참조 카운트로 여러 변수가 함께 소유합니다. 마지막 소유자가 사라질 때 해제됩니다.";
    }
    const badge = el("span", text, "viz-own-badge own-" + own.state);
    badge.title = title;
    if (own.alloc) {
      badge.title += ` 눌러서 A${own.alloc}의 소유권 경로 보기.`;
      badge.classList.add("linked");
      badge.addEventListener("click", () => highlightOwnPath(own.alloc));
    }
    return badge;
  }

  const OWN_ICONS = { create: "●", move: "→", return: "↩", borrow: "&", share: "+", unshare: "−", drop: "✕" };

  function highlightOwnPath(allocId) {
    const row = $("viz-own-paths")?.querySelector(`[data-alloc="${allocId}"]`);
    if (!row) return;
    row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    row.classList.remove("flash");
    void row.offsetWidth;
    row.classList.add("flash");
  }

  /* One row per heap value (Rust): its path through owners, borrows and the drop, up to the current
   * step in full colour and later steps dimmed. */
  function renderOwnership(step) {
    const section = $("viz-own-section");
    if (!section) return;
    const allocs = pyViz?.kind === "rust" ? pyViz.ownership || [] : [];
    section.hidden = !allocs.length;
    if (!allocs.length) return;
    const current = pyStepIdx;
    const touched = new Set((step.ownEvents || []).map((e) => e.alloc).filter(Boolean));
    const rows = allocs.map((alloc) => {
      const born = alloc.path[0]?.step ?? 0;
      const dropped = alloc.path.find((e) => e.kind === "drop");
      const alive = born <= current && !(dropped && dropped.step <= current);
      const row = el("div", undefined, "viz-own-row" + (alive ? " alive" : born > current ? " future" : " gone")
        + (touched.has(alloc.id) ? " touched" : ""));
      row.dataset.alloc = String(alloc.id);
      const head = el("div", undefined, "viz-own-row-head");
      const tag = el("span", "A" + alloc.id, "viz-ref-badge viz-own-id");
      tag.title = `힙 할당 A${alloc.id}: 소유권 경로에서 이 값을 가리키는 번호`;
      head.append(tag, el("strong", alloc.type || "값"));
      head.append(el("span", alive ? "살아 있음" : born > current ? "아직 없음" : "해제됨", "viz-own-status"));
      row.append(head);
      const chain = el("div", undefined, "viz-own-chain");
      for (const event of alloc.path) {
        const chip = el("button", undefined, "own-chip kind-" + event.kind
          + (event.step > current ? " future" : "") + (event.step === current ? " now" : ""));
        chip.type = "button";
        const label = event.kind === "drop" ? "해제" : event.kind === "borrow" ? (event.mut ? "&mut " : "&") + event.to
          : event.kind === "unshare" ? (event.from || "공유 해제") : event.to || event.from || "";
        chip.append(el("span", OWN_ICONS[event.kind] || "•", "own-chip-icon"), el("span", label));
        chip.title = `${event.step + 1}단계 · ${event.text}`;
        chip.addEventListener("click", () => renderPyStep(event.step));
        chain.append(chip);
      }
      row.append(chain);
      return row;
    });
    $("viz-own-paths").replaceChildren(...rows);
  }

  /* Data structure / graph view of the current execution step. */
  function renderStruct() {
    if (!structView) return;
    const step = pyViz?.steps?.[pyStepIdx] || null;
    const prev = pyStepIdx > 0 ? pyViz.steps[pyStepIdx - 1] : null;
    const graphs = step ? QNBStructViz.detectAll(step) : [];
    // A graph-shaped variable switches the default view to 그래프 the first time it appears.
    const clearlyGraph = graphs.find((g) => /adjacency|objects/.test(g.kind) || /^(g|graph|adj|net|network)$/i.test(g.name));
    if (clearlyGraph && !renderStruct.autoSwitched && structMode === "structure") {
      renderStruct.autoSwitched = true;
      structMode = "graph";
    }
    for (const mode of ["structure", "graph"]) {
      $("viz-struct-mode-" + mode).setAttribute("aria-pressed", String(mode === structMode));
    }
    const select = $("viz-struct-target");
    select.hidden = structMode === "structure" || graphs.length < 2;
    const names = graphs.map((g) => g.name);
    if (select.dataset.names !== names.join("\u0000")) {
      select.dataset.names = names.join("\u0000");
      select.replaceChildren(...graphs.map((g) => new Option(`${g.name} (정점 ${g.nodes.length})`, g.name)));
    }
    if (!names.includes(structView.target)) structView.target = names[0] || null;
    select.value = structView.target || "";
    structView.mode = structMode;
    structView.set(step, prev);
  }

  function renderPythonViz(viz, context = {}) {
    stopPyPlay();
    lastCodeCursorKey = null;
    pyViz = viz;
    pyContext = context;
    if (viz?.callEdges?.length) {
      runtimeCallEdges = viz.callEdges;
      applyProjectFlow();
    }
    switchPane("python");

    const hasSteps = Boolean(viz?.steps?.length);
    $("viz-py-empty").hidden = Boolean(viz);
    $("viz-py-content").hidden = !viz;
    if (!viz) return;

    renderCodePipeline(viz);
    const slider = $("viz-py-slider");
    slider.max = String(Math.max(0, (viz.steps?.length || 1) - 1));
    slider.disabled = !hasSteps;

    renderStruct.autoSwitched = false;
    structMode = "structure";
    if (hasSteps) {
      renderPyStep(0);
    } else {
      $("viz-py-counter").textContent = "0 / 0";
      $("viz-py-line-bar").hidden = true;
      $("viz-py-explain").replaceChildren(el("p", "실행 단계가 기록되지 않았습니다.", "viz-step-hint"));
      $("viz-py-stack").replaceChildren();
      $("viz-py-heap").replaceChildren();
      $("viz-py-stdout").textContent = "";
    }
  }

  function buildRuntimeTraceCounts() {
    const counts = new Map();
    if (!projectData || !runtimeCallEdges.length) return counts;
    const byFunc = new Map();
    const byGlobal = new Map();
    for (const node of projectData.nodes) {
      if (node.kind === "file") continue;
      const filePath = node.path.startsWith("/") ? node.path : "/" + node.path;
      const qn = node.qualname || node.name;
      const dotted = qn.replace(/::/g, ".");
      byFunc.set(`${filePath}:${qn}`, node.id);
      byFunc.set(`${filePath}:${node.name}`, node.id);
      byFunc.set(`${filePath}:${dotted}`, node.id);
      byGlobal.set(qn, node.id);
      byGlobal.set(dotted, node.id);
    }
    const resolveNode = (filePath, funcName) => {
      if (!funcName) return null;
      if (funcName === "<module>") return "file:" + filePath;
      const clean = funcName.replace(/\.<init>$/, "");
      const dotted = funcName.replace(/::/g, ".");
      return byFunc.get(`${filePath}:${funcName}`)
        || byFunc.get(`${filePath}:${dotted}`)
        || byFunc.get(`${filePath}:${clean}`)
        || byGlobal.get(funcName)
        || byGlobal.get(dotted)
        || null;
    };
    for (const edge of runtimeCallEdges) {
      const fromNorm = edge.fromFile.startsWith("/") ? edge.fromFile : "/" + edge.fromFile;
      const toNorm = edge.toFile.startsWith("/") ? edge.toFile : "/" + edge.toFile;
      const fromId = resolveNode(fromNorm, edge.fromFunc);
      const toId = resolveNode(toNorm, edge.toFunc);
      if (fromId && toId) {
        const key = `${fromId}->${toId}`;
        counts.set(key, (counts.get(key) || 0) + edge.count);
      }
    }
    return counts;
  }

  function buildFlowSequence(entryId) {
    if (!projectData || !entryId) return [];
    const outgoing = new Map();
    const weight = { imports: 1, contains: 2, inherits: 3, calls: 4, reads: 5, writes: 6 };
    for (const edge of projectData.edges) {
      if (!outgoing.has(edge.from)) outgoing.set(edge.from, []);
      outgoing.get(edge.from).push(edge);
    }
    for (const list of outgoing.values()) {
      list.sort((a, b) => (weight[a.kind] || 9) - (weight[b.kind] || 9));
    }

    const visited = new Set([entryId]);
    const steps = [{ nodeId: entryId, edge: null }];
    const queue = [entryId];
    while (queue.length && steps.length < 40) {
      const cur = queue.shift();
      for (const edge of outgoing.get(cur) || []) {
        steps.push({ nodeId: edge.to, edge });
        if (!visited.has(edge.to)) {
          visited.add(edge.to);
          queue.push(edge.to);
        }
        if (steps.length >= 40) break;
      }
    }
    return steps;
  }

  function applyProjectFlow() {
    if (!projectGraph) return;
    const traceCounts = buildRuntimeTraceCounts();
    if (!flowSteps.length || flowIdx < 0) {
      if (traceCounts.size) {
        const activeEdges = new Set(traceCounts.keys());
        const activeNodes = new Set();
        for (const k of activeEdges) {
          const [a, b] = k.split("->");
          activeNodes.add(a);
          activeNodes.add(b);
        }
        projectGraph.setFlowState({ activeNodes, activeEdges, currentId: null, stepOrder: new Map(), traceCounts });
      } else {
        projectGraph.setFlowState(null);
      }
      return;
    }

    const activeNodes = new Set();
    const activeEdges = new Set();
    const stepOrder = new Map();
    const slice = flowSteps.slice(0, flowIdx + 1);
    slice.forEach((item, i) => {
      activeNodes.add(item.nodeId);
      if (!stepOrder.has(item.nodeId)) stepOrder.set(item.nodeId, i + 1);
      if (item.edge) activeEdges.add(`${item.edge.from}->${item.edge.to}`);
    });
    const current = flowSteps[flowIdx];
    projectGraph.setFlowState({
      activeNodes,
      activeEdges,
      currentId: current.nodeId,
      stepOrder,
      traceCounts,
    });
    const node = projectNodes.get(current.nodeId);
    if (node) {
      const edgeDesc = current.edge ? ` (${current.edge.kind})` : " (시작)";
      $("viz-proj-flow-note").textContent =
        `흐름 ${flowIdx + 1}/${flowSteps.length}: ${node.kind === "file" ? node.path : node.qualname}${edgeDesc}`;
      host?.openAndJump(node.path, node.kind === "file" ? 1 : node.line);
      renderProjectNodeDetail(node);
    }
  }

  function renderProjectNodeDetail(node) {
    const detail = $("viz-proj-detail");
    if (!node) {
      detail.replaceChildren(el("p", "노드를 클릭하거나 위에서 흐름 시작 지점을 선택해 재생해 보세요.", "viz-muted-note"));
      return;
    }
    const out = projectData.edges.filter((e) => e.from === node.id);
    const inc = projectData.edges.filter((e) => e.to === node.id);
    const head = el("div", undefined, "viz-proj-detail-head");
    head.append(
      el("span", node.kind, "viz-decl-kind kind-" + node.kind),
      el("strong", node.kind === "file" ? node.path : node.qualname),
      el("span", `${node.path}${node.line ? ":" + node.line : ""}`, "viz-decl-line"),
    );
    const openBtn = el("button", "편집기에서 보기", "quiet");
    openBtn.type = "button";
    openBtn.onclick = () => host?.openAndJump(node.path, node.kind === "file" ? 1 : node.line);
    const flowBtn = el("button", "여기서 흐름 시작", "quiet");
    flowBtn.type = "button";
    flowBtn.onclick = () => {
      $("viz-proj-entry").value = node.id;
      flowSteps = buildFlowSequence(node.id);
      flowIdx = 0;
      applyProjectFlow();
    };
    const actions = el("div", undefined, "viz-proj-detail-actions");
    actions.append(openBtn, flowBtn);

    const relSummary = el("p", `나가는 관계 ${out.length}개 · 들어오는 관계 ${inc.length}개`, "viz-muted-note");
    detail.replaceChildren(head, actions, relSummary);
  }

  async function analyzeProject(pathOverride = null) {
    if (!host) return;
    stopFlowPlay();
    const input = $("viz-proj-path");
    let path = (pathOverride ?? input.value ?? "/").trim() || "/";
    if (path.startsWith("/workspace")) path = path.slice("/workspace".length) || "/";
    if (!path.startsWith("/")) path = "/" + path;
    if (path.length > 1) path = path.replace(/\/+$/, "");
    input.value = path;
    $("viz-proj-status").textContent = "분석 중…";
    try {
      const data = await host.api("code-graph?" + new URLSearchParams({ path }));
      projectData = data;
      projectNodes = new Map(data.nodes.map((n) => [n.id, n]));
      flowSteps = [];
      flowIdx = -1;

      const entrySelect = $("viz-proj-entry");
      const candidates = data.nodes.filter((n) => n.kind === "file" || n.kind === "function");
      entrySelect.replaceChildren(
        (() => {
          const opt = el("option", "흐름 시작 노드 선택…");
          opt.value = "";
          return opt;
        })(),
        ...candidates.slice(0, 80).map((n) => {
          const opt = el("option", n.kind === "file" ? `📄 ${n.path}` : `ƒ ${n.qualname} (${n.path})`);
          opt.value = n.id;
          return opt;
        }),
      );
      const preferred = candidates.find((n) => ["main", "main.cpp", "Main.java", "Main.main", "main.rs", "simulate.py"].includes(n.name)) || candidates[0];
      if (preferred) {
        entrySelect.value = preferred.id;
        flowSteps = buildFlowSequence(preferred.id);
      }

      $("viz-proj-status").textContent =
        `파일 ${data.fileCount} · 노드 ${data.nodes.length} · 간선 ${data.edges.length}`;
      projectGraph.render({ nodes: data.nodes, edges: data.edges }, selectedProjNode);
      applyProjectFlow();
      renderProjectNodeDetail(selectedProjNode ? projectNodes.get(selectedProjNode) : null);
    } catch (err) {
      $("viz-proj-status").textContent = err.message;
    }
  }

  async function launchExample(example) {
    if (!host) return;
    $("examples-dialog")?.close();
    setStudioVisible(true);
    let ready = false;
    await host.runTask(async () => {
      await host.ensureDir("/examples");
      if (example.projectPath) await host.ensureDir(example.projectPath);
      for (const [path, content] of Object.entries(example.files)) {
        await host.writeOrUpdateFile(path, content);
      }
      await host.refreshExplorer();
      await host.openFile(example.entryPath);
      ready = true;
    });
    if (!ready) return;
    if (example.runMode === "notebook-first-code") {
      await host.runFirstCodeCell(example.entryPath);
    } else {
      await host.runPlainFile(example.entryPath);
      if (example.runMode === "plain-and-project") {
        $("viz-proj-path").value = example.projectPath;
        await analyzeProject(example.projectPath);
      }
    }
  }

  /* Examples are grouped by what they teach, not by language. */
  const EXAMPLE_CATEGORIES = [
    { key: "proof", icon: "⊢", label: "증명 · 논리", hint: "Lean 4 전술이 가정과 목표를 한 줄씩 바꾸는 과정", ids: ["lean-induction", "lean-logic"] },
    { key: "category", icon: "𝒞", label: "범주론", hint: "가환 도식과 함자·자연변환·수반으로 보는 등식 증명", ids: ["category-naturality", "category-adjunction-product"] },
    { key: "catdb", icon: "⊞", label: "범주형 데이터베이스", hint: "스키마 = 범주, 인스턴스 = 함자 · 지정 DB에 저장되는 테이블과 Δ·Σ 데이터 이전", ids: ["catdb-university", "catdb-migration"] },
    { key: "algorithm", icon: "↻", label: "알고리즘 · 재귀", hint: "호출 스택이 쌓이고 풀리며 값이 돌아오는 흐름", ids: ["python-mergesort", "java-recursion-bst", "rust-bst", "rust-panic"] },
    { key: "structure", icon: "▤", label: "자료구조 · 포인터", hint: "노드와 포인터가 이어지는 모습을 상자와 화살표로", ids: ["cpp-pointers-list", "py-linked-tree", "rust-linked-list", "rust-rc-refcell"] },
    { key: "graph", icon: "◉", label: "그래프", hint: "그래프 G = (V, E)와 가중 그래프 위의 탐색 상태(방문·큐·거리)", ids: ["py-bfs-graph", "py-dijkstra-graph", "cpp-stl-project", "rust-bfs", "rust-dijkstra"] },
    { key: "project", icon: "⇄", label: "멀티파일 프로젝트", hint: "여러 파일이 import·호출로 협력하는 구조", ids: ["python-orbit-project", "java-oop-project", "rust-module-project"] },
    { key: "plot", icon: "📐", label: "좌표계", hint: "식·부등식·배열·반복문을 2D · 3D 그래프로", ids: ["plot-2d", "plot-3d"] },
  ];
  const LANG_LABEL = { lean4: "Lean 4", category: ".cat", python: "Python", cpp: "C++", java: "Java", rust: "Rust", plot: ".plot" };

  function exampleCategories() {
    const placed = new Set(EXAMPLE_CATEGORIES.flatMap((c) => c.ids));
    const groups = EXAMPLE_CATEGORIES.map((c) => ({ ...c, examples: c.ids.map((id) => EXAMPLES.find((ex) => ex.id === id)).filter(Boolean) }));
    // anything added later without a category still shows up
    const rest = EXAMPLES.filter((ex) => !placed.has(ex.id));
    if (rest.length) groups.push({ key: "etc", icon: "✦", label: "기타", hint: "", examples: rest });
    return groups.filter((g) => g.examples.length);
  }

  function renderExamplesGallery() {
    const groups = exampleCategories();
    if (activeExampleFilter !== "all" && !groups.some((g) => g.key === activeExampleFilter)) activeExampleFilter = "all";
    const renderFilters = (bar) => {
      if (!bar) return;
      bar.setAttribute("aria-label", "예제 카테고리");
      const options = [{ key: "all", label: "전체", icon: "", count: EXAMPLES.length }, ...groups.map((g) => ({ ...g, count: g.examples.length }))];
      bar.replaceChildren(...options.map((opt) => {
        const btn = el("button", undefined, "examples-filter-btn" + (activeExampleFilter === opt.key ? " active" : ""));
        btn.type = "button";
        btn.setAttribute("aria-pressed", String(activeExampleFilter === opt.key));
        btn.append((opt.icon ? opt.icon + " " : "") + opt.label, el("span", String(opt.count), "examples-filter-count"));
        btn.onclick = () => {
          activeExampleFilter = opt.key;
          renderExamplesGallery();
        };
        return btn;
      }));
    };
    const card = (ex) => {
      const node = el("article", undefined, "example-card");
      const top = el("div", undefined, "example-card-top");
      top.append(el("span", ex.badge, "example-badge"), el("span", LANG_LABEL[ex.langGroup] || ex.langGroup, "example-lang lang-" + ex.langGroup));
      node.append(
        top,
        el("h3", ex.title),
        el("p", ex.description),
        (() => {
          const btn = el("button", "열고 시각화 실행 →", "primary");
          btn.type = "button";
          btn.onclick = () => launchExample(ex);
          return btn;
        })(),
      );
      return node;
    };
    const render = (target) => {
      if (!target) return;
      const shown = activeExampleFilter === "all" ? groups : groups.filter((g) => g.key === activeExampleFilter);
      target.replaceChildren(...shown.map((g) => {
        const section = el("section", undefined, "example-group");
        section.dataset.category = g.key;
        const head = el("header", undefined, "example-group-head");
        head.append(el("span", g.icon, "example-group-icon"), el("h4", g.label), el("span", `${g.examples.length}개`, "example-group-count"));
        if (g.hint) head.append(el("small", g.hint, "example-group-hint"));
        const grid = el("div", undefined, "example-group-grid");
        grid.append(...g.examples.map(card));
        section.append(head, grid);
        return section;
      }));
    };
    renderFilters($("examples-filter-bar"));
    renderFilters($("welcome-examples-filter"));
    render($("examples-list"));
    render($("welcome-examples-grid"));
  }

  function initResizer() {
    const resizer = $("split-resizer");
    const split = $("workbench-split");
    const studio = $("viz-studio");
    if (!resizer || !split || !studio) return;

    const STORAGE_KEY = "qnb:panel:vizWidth";
    try {
      const saved = Number(localStorage.getItem(STORAGE_KEY));
      if (saved >= 240) studio.style.flexBasis = `${saved}px`;
    } catch { /* ignore storage errors */ }

    let dragging = false;
    let latestWidth = null;
    resizer.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      dragging = true;
      resizer.setPointerCapture(event.pointerId);
      document.body.classList.add("resizing-split");
    });
    resizer.addEventListener("pointermove", (event) => {
      if (!dragging) return;
      const rect = split.getBoundingClientRect();
      latestWidth = Math.round(Math.max(240, Math.min(rect.width - 240, rect.right - event.clientX)));
      studio.style.flexBasis = `${latestWidth}px`;
    });
    const finish = () => {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove("resizing-split");
      if (latestWidth) {
        try { localStorage.setItem(STORAGE_KEY, String(latestWidth)); } catch { /* ignore */ }
      }
      if (activePane === "project") projectGraph?.fit();
    };
    resizer.addEventListener("pointerup", finish);
    resizer.addEventListener("pointercancel", finish);
    resizer.addEventListener("dblclick", () => {
      studio.style.flexBasis = "";
      latestWidth = null;
      try { localStorage.removeItem(STORAGE_KEY); } catch { /* ignore */ }
      if (activePane === "project") projectGraph?.fit();
    });
  }

  function init(callbacks) {
    host = callbacks;
    renderExamplesGallery();
    initResizer();

    projectGraph = new QNBGraph.CodeGraph($("viz-project-canvas"), (id) => {
      selectedProjNode = id;
      const node = projectNodes.get(id);
      projectGraph.render({ nodes: projectData.nodes, edges: projectData.edges }, id);
      if (node) {
        renderProjectNodeDetail(node);
        host?.openAndJump(node.path, node.kind === "file" ? 1 : node.line);
      }
    });

    $("viz-tab-lean").onclick = () => switchPane("lean");
    $("viz-tab-python").onclick = () => switchPane("python");
    $("viz-tab-category").onclick = () => switchPane("category");
    $("viz-tab-project").onclick = () => switchPane("project");
    $("viz-tab-branch").onclick = () => switchPane("branch");
    $("viz-tab-plot").onclick = () => switchPane("plot");
    $("viz-tab-orch").onclick = () => switchPane("orch");
    window.QNBPlot?.mount(host);
    window.QNBOrch?.mount(host);
    if (window.QNBStructViz && $("viz-struct-canvas")) {
      structView = new QNBStructViz.View($("viz-struct-canvas"));
      for (const mode of ["structure", "graph"]) {
        $("viz-struct-mode-" + mode).onclick = () => { structMode = mode; renderStruct.autoSwitched = true; renderStruct(); };
      }
      $("viz-struct-target").onchange = (event) => { structView.target = event.target.value; structView.draw(); };
    }
    $("viz-close").onclick = () => setStudioVisible(false);
    $("viz-toggle").onclick = () => setStudioVisible(!studioOpen);

    $("viz-cat-first").onclick = () => { stopCatPlay(); renderCatStep(0); };
    $("viz-cat-prev").onclick = () => { stopCatPlay(); renderCatStep(catStepIdx - 1); };
    $("viz-cat-next").onclick = () => { stopCatPlay(); renderCatStep(catStepIdx + 1); };
    $("viz-cat-last").onclick = () => { stopCatPlay(); renderCatStep((catViz?.steps?.length || 1) - 1); };
    $("viz-cat-slider").oninput = (e) => { stopCatPlay(); renderCatStep(Number(e.target.value)); };
    $("viz-cat-play").onclick = () => {
      if (catTimer) return stopCatPlay();
      if (!catViz?.steps?.length) return;
      if (catStepIdx >= catViz.steps.length - 1) renderCatStep(0);
      $("viz-cat-play").textContent = "⏸ 일시정지";
      catTimer = setInterval(() => {
        if (catStepIdx >= catViz.steps.length - 1) return stopCatPlay();
        renderCatStep(catStepIdx + 1);
      }, 950);
    };
    const setCatMode = (mode) => {
      catMode = mode;
      for (const key of ["derive", "commute", "context", "erd", "edit"]) {
        $("viz-cat-mode-" + key)?.classList.toggle("active", mode === key);
      }
      const isEdit = mode === "edit";
      if ($("viz-cat-edit-bar")) $("viz-cat-edit-bar").hidden = !isEdit;
      if ($("viz-cat-selection-bar")) $("viz-cat-selection-bar").hidden = !isEdit;
      if (catEditor) {
        catEditor.setActive(isEdit);
        if (isEdit) {
          const target = host?.categoryTarget?.();
          if (target) {
            const src = host.readCategorySource?.(target.path, target.cell);
            if (typeof src === "string") catSourceText = src;
          }
          catEditor.syncFromText(catSourceText);
          $("viz-cat-canvas")?.focus();
        }
      }
      if (!isEdit) drawCategoryCanvas();
    };
    $("viz-cat-mode-derive").onclick = () => setCatMode("derive");
    $("viz-cat-mode-commute").onclick = () => setCatMode("commute");
    $("viz-cat-mode-context").onclick = () => setCatMode("context");
    if ($("viz-cat-mode-erd")) $("viz-cat-mode-erd").onclick = () => setCatMode("erd");
    if ($("viz-cat-mode-edit")) $("viz-cat-mode-edit").onclick = () => setCatMode("edit");

    if (window.QNBCatEdit && $("viz-cat-canvas")) {
      catEditor = new window.QNBCatEdit.CanvasEditor($("viz-cat-canvas"), $("viz-cat-inline-overlay"), {
        getText: () => {
          const target = host?.categoryTarget?.();
          if (target) {
            const txt = host.readCategorySource?.(target.path, target.cell);
            if (typeof txt === "string") return txt;
          }
          return catSourceText;
        },
        setText: (nextText) => {
          catSourceText = nextText;
          const target = host?.categoryTarget?.();
          if (target) host.writeCategorySource?.(target.path, target.cell, nextText);
        },
        onSelectionChange: (sel, parsed) => renderCatSelectionBar(sel, parsed),
        onToolChange: (tool) => {
          document.querySelectorAll("#viz-cat-edit-bar [data-catedit-tool]").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.cateditTool === tool);
          });
        },
        onLineFocus: (line) => {
          const target = host?.categoryTarget?.();
          if (target && line) host?.highlightLine(target.path, target.cell, line, "lean", false);
        },
        onOpenMigrate: () => toggleCatMigratePanel(true),
      });
    }

    $("viz-cat-edit-bar")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button");
      if (!btn || !catEditor) return;
      if (btn.dataset.cateditTool) {
        catEditor.setTool(btn.dataset.cateditTool);
        $("viz-cat-canvas")?.focus();
        return;
      }
      const act = btn.dataset.cateditAction;
      if (act === "schema" || act === "category") {
        catEditor.nextFrameKind = act;
        catEditor.promptAddSchema(500, 260);
      } else if (act === "entity") {
        const scName = catEditor.selection?.schema || catEditor.parsed.frames[0]?.name;
        if (scName) {
          const f = catEditor.scene.schemas.find((s) => s.schema.name === scName)?.frame || { x: 400, y: 260, w: 0, h: 0 };
          catEditor.promptAddEntity(scName, f.x + f.w / 2, f.y + f.h / 2);
        } else {
          catEditor.promptAddSchema(500, 260);
        }
      } else if (act === "attr") {
        if (catEditor.selection?.entity && catEditor.selection?.schema) {
          const node = catEditor.scene.entityNodes.get(`${catEditor.selection.schema}.${catEditor.selection.entity}`);
          catEditor.promptAddAttr(catEditor.selection.schema, catEditor.selection.entity, node?.x || 400, node?.y || 260);
        } else {
          catEditor.showToast("속성을 추가할 대상(entity)을 먼저 클릭하세요.", true);
        }
      } else if (act === "mapping") {
        // Functors between general categories, or schema mappings between database schemas.
        const selKind = catEditor.parsed.frames.find((f) => f.name === catEditor.selection?.schema)?.kind;
        const pool = selKind === "category" || !catEditor.parsed.schemas.length
          ? catEditor.parsed.categories : catEditor.parsed.schemas;
        const isCat = pool === catEditor.parsed.categories;
        if (!pool.length || (!isCat && pool.length < 2)) {
          catEditor.showToast(isCat ? "함자를 만들 범주가 없습니다." : "매핑을 만들려면 최소 2개의 스키마가 필요합니다.", true);
          return;
        }
        const names = pool.map((s) => s.name);
        catEditor.openPopover(500, 240, isCat ? "새 함자 (Functor)" : "새 스키마 함자 (Mapping)", [
          { key: "name", label: "함자 이름", value: "F" },
          { key: "source", label: isCat ? "원본 범주" : "원본 스키마", type: "select", options: names, value: names[0] },
          { key: "target", label: isCat ? "대상 범주" : "대상 스키마", type: "select", options: names, value: names[1] || names[0] },
        ], (vals) => {
          const ok = catEditor.applyMutation({ type: "addMapping", name: vals.name, source: vals.source, target: vals.target });
          if (!ok) return "매핑을 추가할 수 없습니다.";
        });
      } else if (act === "evolve") {
        const selected = catEditor.parsed.schemas.find((s) => s.name === catEditor.selection?.schema);
        const scName = selected?.name || catEditor.parsed.schemas[0]?.name;
        if (!scName) {
          catEditor.showToast("진화 복제할 스키마가 없습니다.", true);
          return;
        }
        const res = catEditor.applyMutation({ type: "cloneSchemaForEvolution", schema: scName });
        if (res) {
          catEditor.showToast(`${scName} → ${res.newSchema} 복제 및 진화 함자 ${res.newMapping} 생성됨`);
          toggleCatMigratePanel(true, { mapping: res.newMapping });
        }
      } else if (act === "migrate") {
        toggleCatMigratePanel();
      } else if (act === "run") {
        catKeepEditOnRun = true;
        const target = host?.categoryTarget?.();
        host?.runCategoryTarget?.(target?.path, target?.cell);
      }
    });

    if ($("viz-cat-start-editor")) {
      $("viz-cat-start-editor").onclick = () => startCatEditor();
    }

    $("viz-cat-zoom-in").onclick = () => {
      if (catMode === "edit" && catEditor) { catEditor.zoom = Math.min(2.8, catEditor.zoom * 1.18); catEditor.draw(); }
      else { catZoom = Math.min(2.4, catZoom * 1.18); drawCategoryCanvas(); }
    };
    $("viz-cat-zoom-out").onclick = () => {
      if (catMode === "edit" && catEditor) { catEditor.zoom = Math.max(0.45, catEditor.zoom / 1.18); catEditor.draw(); }
      else { catZoom = Math.max(0.55, catZoom / 1.18); drawCategoryCanvas(); }
    };
    $("viz-cat-fit").onclick = () => {
      if (catMode === "edit" && catEditor) catEditor.fitView();
      else { catZoom = 1; catPanX = 0; catPanY = 0; drawCategoryCanvas(); }
    };
    const catCanvas = $("viz-cat-canvas");
    if (catCanvas) {
      let dragging = false, sx = 0, sy = 0;
      catCanvas.addEventListener("pointerdown", (e) => {
        if (catMode === "edit") return;
        dragging = true; sx = e.clientX; sy = e.clientY; catCanvas.setPointerCapture(e.pointerId);
      });
      catCanvas.addEventListener("pointermove", (e) => {
        if (catMode === "edit" || !dragging) return;
        catPanX += e.clientX - sx; catPanY += e.clientY - sy;
        sx = e.clientX; sy = e.clientY;
        drawCategoryCanvas();
      });
      catCanvas.addEventListener("pointerup", () => { dragging = false; });
      catCanvas.addEventListener("pointercancel", () => { dragging = false; });
      catCanvas.addEventListener("wheel", (e) => {
        if (catMode === "edit") return;
        e.preventDefault();
        const factor = Math.exp(-e.deltaY * 0.0012);
        catZoom = Math.max(0.55, Math.min(2.4, catZoom * factor));
        drawCategoryCanvas();
      }, { passive: false });
      catCanvas.addEventListener("dblclick", () => {
        if (catMode === "edit") return;
        const step = catViz?.steps?.[catStepIdx];
        if (step?.dbDiagram) setCatMode("edit");
      });
    }

    const openExamples = () => {
      const dlg = $("examples-dialog");
      if (dlg && !dlg.open) dlg.showModal();
    };
    $("examples-open").onclick = openExamples;
    $("viz-examples-shortcut").onclick = openExamples;
    $("examples-dialog-close").onclick = () => $("examples-dialog").close();
    document.querySelectorAll(".viz-open-examples").forEach((btn) => {
      btn.onclick = openExamples;
    });

    $("viz-lean-first").onclick = () => { stopLeanPlay(); renderLeanStep(0); };
    $("viz-lean-prev").onclick = () => { stopLeanPlay(); renderLeanStep(leanStepIdx - 1); };
    $("viz-lean-next").onclick = () => { stopLeanPlay(); renderLeanStep(leanStepIdx + 1); };
    $("viz-lean-last").onclick = () => { stopLeanPlay(); renderLeanStep((leanViz?.steps?.length || 1) - 1); };
    $("viz-lean-slider").oninput = (e) => { stopLeanPlay(); renderLeanStep(Number(e.target.value)); };
    $("viz-lean-play").onclick = () => {
      if (leanTimer) return stopLeanPlay();
      if (!leanViz?.steps?.length) return;
      if (leanStepIdx >= leanViz.steps.length - 1) renderLeanStep(0);
      $("viz-lean-play").textContent = "⏸ 일시정지";
      leanTimer = setInterval(() => {
        if (leanStepIdx >= leanViz.steps.length - 1) return stopLeanPlay();
        renderLeanStep(leanStepIdx + 1);
      }, 950);
    };

    $("viz-py-first").onclick = () => { stopPyPlay(); renderPyStep(0); };
    $("viz-py-prev").onclick = () => { stopPyPlay(); renderPyStep(pyStepIdx - 1); };
    $("viz-py-next").onclick = () => { stopPyPlay(); renderPyStep(pyStepIdx + 1); };
    $("viz-py-last").onclick = () => { stopPyPlay(); renderPyStep((pyViz?.steps?.length || 1) - 1); };
    $("viz-py-slider").oninput = (e) => { stopPyPlay(); renderPyStep(Number(e.target.value)); };
    $("viz-py-play").onclick = () => {
      if (pyTimer) return stopPyPlay();
      if (!pyViz?.steps?.length) return;
      if (pyStepIdx >= pyViz.steps.length - 1) renderPyStep(0);
      const speed = Number($("viz-py-speed").value) || 520;
      $("viz-py-play").textContent = "⏸ 일시정지";
      pyTimer = setInterval(() => {
        if (pyStepIdx >= pyViz.steps.length - 1) return stopPyPlay();
        renderPyStep(pyStepIdx + 1);
      }, speed);
    };

    $("viz-proj-analyze").onclick = () => analyzeProject();
    $("viz-proj-path").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        analyzeProject();
      }
    });
    $("viz-proj-entry").onchange = (e) => {
      stopFlowPlay();
      flowSteps = buildFlowSequence(e.target.value);
      flowIdx = flowSteps.length ? 0 : -1;
      applyProjectFlow();
    };
    $("viz-proj-prev").onclick = () => {
      stopFlowPlay();
      if (!flowSteps.length) return;
      flowIdx = Math.max(0, flowIdx - 1);
      applyProjectFlow();
    };
    $("viz-proj-next").onclick = () => {
      stopFlowPlay();
      if (!flowSteps.length) return;
      flowIdx = Math.min(flowSteps.length - 1, flowIdx + 1);
      applyProjectFlow();
    };
    $("viz-proj-reset").onclick = () => {
      stopFlowPlay();
      flowIdx = -1;
      $("viz-proj-flow-note").textContent = "노드를 클릭하면 왼쪽 편집기에서 해당 코드 위치로 바로 이동합니다.";
      applyProjectFlow();
    };
    $("viz-proj-play").onclick = () => {
      if (flowTimer) return stopFlowPlay();
      const entryId = $("viz-proj-entry").value;
      if (!flowSteps.length && entryId) flowSteps = buildFlowSequence(entryId);
      if (!flowSteps.length) return;
      if (flowIdx < 0 || flowIdx >= flowSteps.length - 1) flowIdx = 0;
      applyProjectFlow();
      $("viz-proj-play").textContent = "⏸ 일시정지";
      flowTimer = setInterval(() => {
        if (flowIdx >= flowSteps.length - 1) return stopFlowPlay();
        flowIdx += 1;
        applyProjectFlow();
      }, 900);
    };
    $("viz-proj-zoom-in").onclick = () => projectGraph?.zoom(1.25);
    $("viz-proj-zoom-out").onclick = () => projectGraph?.zoom(0.8);
    $("viz-proj-fit").onclick = () => projectGraph?.fit();
  }

  // ---------- category diagrams (tikz-cd style) ----------
  // Two views:
  //  · "commute": the current goal lhs = rhs drawn as a commutative diagram — two paths of arrows
  //    from dom to cod, shared ends pasted (square / triangle / parallel pair / polygon).
  //  · "context": the declarations as a 2-category picture — categories as frames holding their
  //    quivers, functors as arrows between frames, natural transformations as ⇓ 2-cells, F ⊣ G.
  // Labels use light TeX markup from the server: `_{…}` subscript, `^{…}` superscript.

  const CAT_FONT = '"STIX Two Math", "Cambria Math", "Latin Modern Math", "Times New Roman", serif';

  function catPalette(dark) {
    return {
      ink: dark ? "#e5e7eb" : "#111827",
      muted: dark ? "#94a3b8" : "#64748b",
      line: dark ? "#cbd5e1" : "#1f2937",
      frame: dark ? "rgba(148, 163, 184, 0.35)" : "rgba(71, 85, 105, 0.32)",
      frameFill: dark ? "rgba(30, 41, 59, 0.35)" : "rgba(248, 250, 252, 0.9)",
      bg: dark ? "#0f172a" : "#ffffff",
      changed: "#d97706",
      ok: dark ? "#34d399" : "#059669",
      open: dark ? "#fbbf24" : "#b45309",
      twocell: dark ? "#a5b4fc" : "#4338ca",
      derived: dark ? "#22d3ee" : "#0e7490",
    };
  }

  /** Parse `_{…}` / `^{…}` markup into runs with a nesting level (0 base, ±1 sub/sup, …). */
  function mathRuns(text, level = 0, out = []) {
    let i = 0;
    let buf = "";
    const flush = () => { if (buf) { out.push({ text: buf, level }); buf = ""; } };
    while (i < text.length) {
      const ch = text[i];
      if ((ch === "_" || ch === "^") && text[i + 1] === "{") {
        let depth = 1;
        let j = i + 2;
        while (j < text.length && depth) { if (text[j] === "{") depth++; else if (text[j] === "}") depth--; j++; }
        flush();
        mathRuns(text.slice(i + 2, j - 1), ch === "_" ? Math.min(level, 0) - 1 : Math.max(level, 0) + 1, out);
        i = j;
        continue;
      }
      buf += ch;
      i++;
    }
    flush();
    return out;
  }

  function mathFont(size, level, weight = "") {
    const s = level === 0 ? size : size * (Math.abs(level) === 1 ? 0.7 : 0.58);
    return `${weight ? weight + " " : ""}italic ${s.toFixed(1)}px ${CAT_FONT}`;
  }

  function measureMath(ctx, text, size, weight) {
    let w = 0;
    for (const run of mathRuns(text)) { ctx.font = mathFont(size, run.level, weight); w += ctx.measureText(run.text).width; }
    return w;
  }

  function drawMath(ctx, text, x, y, size, color, align = "center", weight = "") {
    const width = measureMath(ctx, text, size, weight);
    let cx = align === "center" ? x - width / 2 : align === "right" ? x - width : x;
    ctx.save();
    ctx.fillStyle = color;
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    for (const run of mathRuns(text)) {
      ctx.font = mathFont(size, run.level, weight);
      const dy = run.level < 0 ? size * 0.28 : run.level > 0 ? -size * 0.36 : 0;
      ctx.fillText(run.text, cx, y + dy);
      cx += ctx.measureText(run.text).width;
    }
    ctx.restore();
    return width;
  }

  /** A diagram object: a label with a (clip) box arrows stop at. */
  function catNode(ctx, label, x, y, size = 24) {
    const w = measureMath(ctx, label, size) + 12;
    return { label, x, y, w, h: size + 10, size };
  }

  /** Point where the ray from the box centre towards (tx, ty) leaves the box. */
  function boxExit(node, tx, ty, pad = 3) {
    const dx = tx - node.x;
    const dy = ty - node.y;
    if (!dx && !dy) return { x: node.x, y: node.y };
    const hw = node.w / 2 + pad;
    const hh = node.h / 2 + pad;
    const t = Math.min(dx ? hw / Math.abs(dx) : Infinity, dy ? hh / Math.abs(dy) : Infinity);
    return { x: node.x + dx * t, y: node.y + dy * t };
  }

  /**
   * Draw an arrow between two nodes.  `bend` bows the arrow (px, + = to the left of travel);
   * `away` is a point the label should be placed away from (the inside of a diagram cell).
   */
  function catArrow(ctx, a, b, opts = {}) {
    const { bend = 0, label = "", kind = "morphism", color, labelColor, away = null, width = 1.5, labelSize = 19 } = opts;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;
    const cx = (a.x + b.x) / 2 + nx * bend;
    const cy = (a.y + b.y) / 2 + ny * bend;
    const s = boxExit(a, cx, cy);
    const e = boxExit(b, cx, cy, 5);
    const qx = 2 * cx - (s.x + e.x) / 2;   // control point so the curve passes through (cx, cy)
    const qy = 2 * cy - (s.y + e.y) / 2;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineCap = "round";
    if (kind === "universal") ctx.setLineDash([7, 5]);
    if (kind === "identity") {
      // An identity is drawn as an equality: a double line, no head.
      for (const off of [-2.2, 2.2]) {
        ctx.beginPath();
        ctx.moveTo(s.x + nx * off, s.y + ny * off);
        ctx.quadraticCurveTo(qx + nx * off, qy + ny * off, e.x + nx * off, e.y + ny * off);
        ctx.stroke();
      }
    } else {
      ctx.beginPath();
      ctx.moveTo(s.x, s.y);
      ctx.quadraticCurveTo(qx, qy, e.x, e.y);
      ctx.stroke();
      ctx.setLineDash([]);
      // tikz-cd "to" head: two short curved strokes.
      const ang = Math.atan2(e.y - qy, e.x - qx);
      const hl = 9 + width;
      for (const sgn of [-1, 1]) {
        const ha = ang + sgn * 0.42;
        ctx.beginPath();
        ctx.moveTo(e.x, e.y);
        ctx.quadraticCurveTo(e.x - hl * 0.55 * Math.cos(ang), e.y - hl * 0.55 * Math.sin(ang),
          e.x - hl * Math.cos(ha), e.y - hl * Math.sin(ha));
        ctx.stroke();
      }
      if (kind === "iso") {   // ≅ written over the middle of the arrow
        drawMath(ctx, "≅", cx - nx * 12, cy - ny * 12, 15, color);
      }
    }
    ctx.restore();
    if (label && kind !== "identity") {
      const lw = measureMath(ctx, label, labelSize);
      let side = 1;
      if (away) {
        const vx = cx - away.x;
        const vy = cy - away.y;
        side = vx * nx + vy * ny >= 0 ? 1 : -1;
      } else if (bend) side = Math.sign(bend);
      const off = Math.abs(nx) * (lw / 2) + Math.abs(ny) * (labelSize * 0.55) + 7;
      drawMath(ctx, label, cx + nx * side * off, cy + ny * side * off, labelSize, labelColor || color);
    }
    return { cx, cy };
  }

  function catLoop(ctx, a, opts = {}) {
    const { label = "", color, labelColor, up = true, r = 22, labelSize = 19 } = opts;
    const dir = up ? -1 : 1;
    const cy = a.y + dir * (a.h / 2 + r);
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.ellipse(a.x, cy, r * 0.9, r, 0, up ? 0.68 * Math.PI : -0.32 * Math.PI, up ? 2.32 * Math.PI : 1.32 * Math.PI);
    ctx.stroke();
    const tipA = up ? 2.32 * Math.PI : 1.32 * Math.PI;
    const tx = a.x + r * 0.9 * Math.cos(tipA);
    const ty = cy + r * Math.sin(tipA);
    for (const sgn of [-1, 1]) {
      const ha = (up ? 1.55 : -1.55) + sgn * 0.45;
      ctx.beginPath();
      ctx.moveTo(tx, ty);
      ctx.lineTo(tx - 9 * Math.cos(ha), ty - 9 * Math.sin(ha));
      ctx.stroke();
    }
    ctx.restore();
    if (label) drawMath(ctx, label, a.x, cy + dir * (r + 13), labelSize, labelColor || color);
  }

  /** Lay out a path diagram (see category.py path_diagram) in unit-free world coordinates. */
  function layoutPathDiagram(ctx, d) {
    const U = 190;
    const V = 150;
    const nodes = [];
    const arrows = [];
    const add = (label, x, y) => { const n = catNode(ctx, label, x, y); nodes.push(n); return n; };
    const p = d.top.length;
    const q = d.bottom.length;

    // Region (split S → merge M) first, at the origin; prefix/suffix chains hang off it.
    let S;
    let M;
    let regionCentre = null;
    const placeChain = (from, list, pts, lastNode, group) => {
      let prev = from;
      list.forEach((arrow, i) => {
        const next = i === list.length - 1 && lastNode ? lastNode : add(arrow.dstMath, pts[i].x, pts[i].y);
        arrows.push({ from: prev, to: next, arrow, bend: pts[i].bend || 0, group });
        prev = next;
      });
    };
    const startMath = d.prefix.length ? d.prefix[d.prefix.length - 1].dstMath : d.domMath;
    if (p === 0 && q === 0) {
      S = M = add(startMath, 0, 0);
    } else if (p === 0 || q === 0) {
      // One side is the identity on S: the other path is a loop back to S.
      S = M = add(startMath, 0, 0);
      const loop = p ? d.top : d.bottom;
      const loopGroup = p ? "top" : "bottom";
      if (loop.length === 1) {
        arrows.push({ from: S, to: S, arrow: loop[0], loop: true, group: loopGroup });
      } else {
        // Nodes on a circle standing on S (S at its bottom), walked anticlockwise on screen.
        const k = loop.length;
        const R = k === 2 ? V * 0.6 : V * 0.75;
        const bend = k === 2 ? 46 : 0;   // two arrows between the same pair bow apart (a lens)
        const pts = [];
        for (let i = 1; i < k; i++) {
          const ang = Math.PI / 2 - (Math.PI * 2 * i) / k;
          pts.push({ x: Math.cos(ang) * R * 1.25, y: -R + Math.sin(ang) * R, bend });
        }
        pts.push({ x: 0, y: 0, bend });
        placeChain(S, loop, pts, S, loopGroup);
        regionCentre = { x: 0, y: -R };
      }
    } else if (p === 1 && q === 1) {
      S = add(startMath, 0, 0);
      M = add(d.top[0].dstMath, U * 1.25, 0);
      arrows.push({ from: S, to: M, arrow: d.top[0], bend: 34, group: "top" });
      arrows.push({ from: S, to: M, arrow: d.bottom[0], bend: -34, group: "bottom" });
      regionCentre = { x: U * 0.62, y: 0 };
    } else if (p === 2 && q === 2) {
      // The commutative square.
      S = add(startMath, 0, 0);
      M = add(d.top[1].dstMath, U, V);
      placeChain(S, d.top, [{ x: U, y: 0 }, { x: U, y: V }], M, "top");
      placeChain(S, d.bottom, [{ x: 0, y: V }, { x: U, y: V }], M, "bottom");
      regionCentre = { x: U / 2, y: V / 2 };
    } else if ((p === 2 && q === 1) || (p === 1 && q === 2)) {
      // The commutative triangle; the longer side goes round the corner.
      const two = p === 2 ? d.top : d.bottom;
      const one = p === 2 ? d.bottom : d.top;
      S = add(startMath, 0, 0);
      M = add(two[1].dstMath, U, V);
      placeChain(S, two, [{ x: U, y: 0 }, { x: U, y: V }], M, p === 2 ? "top" : "bottom");
      arrows.push({ from: S, to: M, arrow: one[0], group: p === 2 ? "bottom" : "top" });
      regionCentre = { x: U * 0.68, y: V * 0.32 };
    } else {
      const span = Math.max(p, q) * U * 0.82;
      S = add(startMath, 0, 0);
      M = add((d.top[p - 1] || d.bottom[q - 1]).dstMath, span, 0);
      const side = (n, dir) => {
        const pts = [];
        for (let i = 1; i < n; i++) {
          const t = i / n;
          pts.push({ x: span * t, y: dir * V * 0.85 * Math.sin(Math.PI * t) ** 0.6 });
        }
        pts.push({ x: span, y: 0 });
        return pts;
      };
      placeChain(S, d.top, side(p, -1), M, "top");
      placeChain(S, d.bottom, side(q, 1), M, "bottom");
      regionCentre = { x: span / 2, y: 0 };
    }

    // Prefix: chain into S from the left, along S's row.
    let prev = null;
    if (d.prefix.length) {
      const k = d.prefix.length;
      prev = add(d.domMath, S.x - U * k, S.y);
      d.prefix.forEach((arrow, i) => {
        const next = i === k - 1 ? S : add(arrow.dstMath, S.x - U * (k - 1 - i), S.y);
        arrows.push({ from: prev, to: next, arrow, chain: true, group: "prefix" });
        prev = next;
      });
    }
    // Suffix: chain out of M to the right, along M's row.
    prev = M;
    d.suffix.forEach((arrow, i) => {
      const next = add(arrow.dstMath, M.x + U * (i + 1), M.y);
      arrows.push({ from: prev, to: next, arrow, chain: true, group: "suffix" });
      prev = next;
    });
    return { nodes, arrows, regionCentre, S, M };
  }

  function previousDiagram(stepIdx) {
    const step = catViz.steps[stepIdx];
    for (let i = stepIdx - 1; i >= 0; i--) {
      const s = catViz.steps[i];
      if (s.theorem && s.theorem === step.theorem && s.diagram) return s.diagram;
      if (s.tactic === "theorem") break;
    }
    return null;
  }

  function fitWorld(ctx, items, box) {
    // items: [{x, y, w, h}] in layout coords → transform into `box` (world coords), never upscaled past 1.15.
    let x0 = Infinity; let y0 = Infinity; let x1 = -Infinity; let y1 = -Infinity;
    for (const it of items) {
      x0 = Math.min(x0, it.x - it.w / 2); x1 = Math.max(x1, it.x + it.w / 2);
      y0 = Math.min(y0, it.y - it.h / 2); y1 = Math.max(y1, it.y + it.h / 2);
    }
    const bw = Math.max(1, x1 - x0);
    const bh = Math.max(1, y1 - y0);
    const k = Math.min(1.15, box.w / bw, box.h / bh);
    ctx.translate(box.x + box.w / 2, box.y + box.h / 2);
    ctx.scale(k, k);
    ctx.translate(-(x0 + x1) / 2, -(y0 + y1) / 2);
    return k;
  }

  function drawCommuteDiagram(ctx, step, pal) {
    const d = step.diagram;
    const solved = d.commutes;
    const prevD = solved ? null : previousDiagram(catStepIdx);  // a solved step shows the original statement
    const prevLabels = prevD ? new Set([...prevD.prefix, ...prevD.top, ...prevD.bottom, ...prevD.suffix].map((a) => a.label)) : null;
    const layout = layoutPathDiagram(ctx, d);

    // Title and the equation as text.
    const title = step.theorem ? `${step.theorem}` : (step.tactic === "axiom" ? "공리" : "");
    ctx.save();
    ctx.font = `600 17px ${CAT_FONT}`;
    ctx.fillStyle = pal.muted;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(`${title}${title ? " · " : ""}범주 ${d.category}`, 40, 40);
    ctx.restore();
    drawMath(ctx, `${d.lhsMath}  =  ${d.rhsMath}`, 500, 560, 21, solved ? pal.ok : pal.ink);
    ctx.save();
    ctx.font = `500 14px sans-serif`;
    ctx.fillStyle = solved ? pal.ok : pal.open;
    ctx.textAlign = "center";
    ctx.fillText(solved ? "✓ 도식이 가환함 (commutes)" : "? 가환성을 증명할 도식", 500, 530);
    ctx.restore();

    ctx.save();
    const items = layout.nodes.map((n) => ({ x: n.x, y: n.y, w: n.w + 140, h: n.h + 90 }));
    fitWorld(ctx, items, { x: 60, y: 70, w: 880, h: 430 });
    const away = layout.regionCentre;
    for (const a of layout.arrows) {
      const changed = prevLabels && !prevLabels.has(a.arrow.label);
      const color = changed ? pal.changed : pal.line;
      const labelColor = changed ? pal.changed : pal.ink;
      if (a.loop) {
        catLoop(ctx, a.from, { label: a.arrow.math, color, labelColor });
      } else {
        catArrow(ctx, a.from, a.to, {
          bend: a.bend || 0, label: a.arrow.math, kind: a.arrow.kind, color, labelColor,
          away: a.chain ? { x: a.from.x, y: a.from.y + 100 } : away, width: changed ? 2.4 : 1.5,
        });
      }
    }
    for (const n of layout.nodes) {
      drawMath(ctx, n.label, n.x, n.y, n.size, pal.ink);
    }
    if (away && (d.top.length || d.bottom.length)) {
      // Cell marker: the equation this region asserts.
      drawMath(ctx, solved ? "=" : "?", away.x, away.y, 26, solved ? pal.ok : pal.open);
    }
    ctx.restore();
  }

  /**
   * Draw a path diagram fitted into `box` (world coordinates). `style(arrow)` may return
   * {color, labelColor, width} to emphasise an arrow; `marker` is written inside the cell.
   */
  function drawPathPanel(ctx, d, box, pal, { style = () => null, marker = null, markerColor } = {}) {
    if (!d) return;
    const layout = layoutPathDiagram(ctx, d);
    ctx.save();
    fitWorld(ctx, layout.nodes.map((n) => ({ x: n.x, y: n.y, w: n.w + 120, h: n.h + 70 })), box);
    const away = layout.regionCentre;
    for (const a of layout.arrows) {
      const hot = style(a) || {};
      const color = hot.color || pal.line;
      const labelColor = hot.labelColor || hot.color || pal.ink;
      if (a.loop) {
        catLoop(ctx, a.from, { label: a.arrow.math, color, labelColor });
      } else {
        catArrow(ctx, a.from, a.to, {
          bend: a.bend || 0, label: a.arrow.math, kind: a.arrow.kind, color, labelColor,
          away: a.chain ? { x: a.from.x, y: a.from.y + 100 } : away, width: hot.width || 1.5,
        });
      }
    }
    for (const n of layout.nodes) drawMath(ctx, n.label, n.x, n.y, n.size, pal.ink);
    if (marker && away && (d.top.length || d.bottom.length)) drawMath(ctx, marker, away.x, away.y, 26, markerColor || pal.ok);
    ctx.restore();
  }

  function panelCaption(ctx, text, x, y, color, align = "left", size = 14, weight = 600) {
    ctx.save();
    ctx.font = `${weight} ${size}px system-ui, sans-serif`;
    ctx.fillStyle = color;
    ctx.textAlign = align;
    ctx.textBaseline = "middle";
    ctx.fillText(text, x, y);
    ctx.restore();
  }

  function panelFrame(ctx, box, pal) {
    ctx.save();
    ctx.fillStyle = pal.frameFill;
    ctx.strokeStyle = pal.frame;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(box.x, box.y, box.w, box.h, 12);
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }

  /** Which arrows of a goal diagram a set of rewrite cells touches (lhs = top, rhs = bottom). */
  function cellArrowStyle(cells, key, color) {
    const sides = { lhs: new Set(), rhs: new Set() };
    for (const c of cells) for (const label of c[key]) sides[c.side].add(label);
    return (a) => {
      const label = a.arrow.label;
      const hit = a.group === "top" ? sides.lhs.has(label)
        : a.group === "bottom" ? sides.rhs.has(label)
          : sides.lhs.has(label) || sides.rhs.has(label);
      return hit ? { color, width: 2.6 } : null;
    };
  }

  /** Previous goal diagram ⇒ next goal diagram, with the commuting cell(s) the step used. */
  function drawDeriveDiagram(ctx, step, pal) {
    const inf = step.inference;
    const cells = inf.cells || [];
    const used = pal.changed;      // the sub-path that is replaced
    const made = pal.derived;      // the sub-path that replaces it
    panelCaption(ctx, `${step.theorem || ""} · ${step.line}행 ${step.tactic}`, 40, 30, pal.muted, "left", 15);
    panelCaption(ctx, inf.operation || "", 960, 30, pal.ink, "right", 15, 700);

    const L = { x: 24, y: 64, w: 410, h: 262 };
    const R = { x: 566, y: 64, w: 410, h: 262 };
    panelFrame(ctx, L, pal);
    panelFrame(ctx, R, pal);
    panelCaption(ctx, "이전 도식 (현재 목표)", L.x + 14, L.y + 18, pal.muted);
    panelCaption(ctx, inf.solved ? "이후 · 원래 도식이 가환함" : "이후 도식 (새 목표)", R.x + 14, R.y + 18, inf.solved ? pal.ok : pal.muted);
    drawPathPanel(ctx, inf.before, { x: L.x + 10, y: L.y + 34, w: L.w - 20, h: L.h - 44 }, pal, {
      style: cellArrowStyle(cells, "redexArrows", used), marker: "?", markerColor: pal.open,
    });
    const after = inf.solved ? step.diagram : inf.after;
    drawPathPanel(ctx, after, { x: R.x + 10, y: R.y + 34, w: R.w - 20, h: R.h - 44 }, pal, {
      style: inf.solved ? () => null : cellArrowStyle(cells, "contractumArrows", made),
      marker: inf.solved ? "=" : "?", markerColor: inf.solved ? pal.ok : pal.open,
    });
    // The inference arrow between the two goals.
    drawMath(ctx, "⟹", 500, 178, 44, pal.ink);
    panelCaption(ctx, step.tactic, 500, 216, pal.ink, "center", 14, 700);
    (inf.rules || []).slice(0, 2).forEach((r, i) => panelCaption(ctx, r.signature, 500, 238 + i * 18, pal.muted, "center", 11, 500));

    // The cells: redex = contractum, which is what licenses replacing one path by the other.
    const B = { x: 24, y: 346, w: 952, h: 232 };
    panelFrame(ctx, B, pal);
    if (!cells.length) {
      panelCaption(ctx, "사용한 가환 칸 없음", B.x + 14, B.y + 18, pal.muted);
      panelCaption(ctx, inf.note || "", 500, B.y + B.h / 2, pal.ink, "center", 15, 500);
      return;
    }
    const w = (B.w - 20) / cells.length;
    cells.forEach((c, i) => {
      const x = B.x + 10 + i * w;
      panelCaption(ctx, `사용한 가환 칸 · ${c.side === "lhs" ? "좌변" : "우변"}에서`, x + 6, B.y + 18, pal.muted);
      drawPathPanel(ctx, c.diagram, { x: x + 4, y: B.y + 36, w: w - 8, h: B.h - 76 }, pal, {
        style: (a) => (a.group === "top" ? { color: used, width: 2.4 } : a.group === "bottom" ? { color: made, width: 2.4 } : null),
        marker: "=", markerColor: pal.ok,
      });
      drawMath(ctx, `${c.redexMath}  ⟹  ${c.contractumMath}`, x + w / 2, B.y + B.h - 22, 17, pal.ink);
    });
    if (inf.note) panelCaption(ctx, inf.note, 500, B.y + B.h + 12, pal.muted, "center", 12, 500);
  }

  /* ---------- categorical database diagrams (schema · mapping · instance) ---------- */

  /**
   * Spread a schema's entities inside a frame: start on an ellipse, then let edges pull and boxes
   * push (box-size aware) for a fixed number of rounds, so the picture is the same on every draw.
   */
  function layoutSchemaGraph(nodes, edges, f) {
    const n = nodes.length;
    const cx = f.x + f.w / 2;
    const cy = f.y + f.h / 2 + 8;
    nodes.forEach((node, i) => {
      const ang = (n === 2 ? Math.PI : -Math.PI / 2) + (2 * Math.PI * i) / Math.max(1, n);
      node.x = n === 1 ? cx : cx + Math.cos(ang) * f.w * 0.3;
      node.y = n === 1 ? cy : cy + Math.sin(ang) * f.h * 0.28;
    });
    const index = new Map(nodes.map((node, i) => [node.meta.id, i]));
    const ideal = Math.min(230, Math.max(150, Math.sqrt((f.w * f.h) / Math.max(1, n)) * 0.7));
    for (let it = 0; it < 300; it++) {
      const step = 14 * (1 - it / 300) + 0.5;
      const disp = nodes.map(() => [0, 0]);
      for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
        const a = nodes[i]; const b = nodes[j];
        let dx = a.x - b.x; let dy = a.y - b.y;
        const d = Math.hypot(dx, dy) || 0.01;
        const room = (a.w + b.w) / 2 * Math.abs(dx / d) + (a.h + b.h) / 2 * Math.abs(dy / d) + 70;
        const force = d < room ? (room - d) * 0.5 + 20 : (ideal * ideal) / d * 0.15;
        dx /= d; dy /= d;
        disp[i][0] += dx * force; disp[i][1] += dy * force;
        disp[j][0] -= dx * force; disp[j][1] -= dy * force;
      }
      for (const e of edges) {
        const i = index.get(e.source); const j = index.get(e.target);
        if (i === undefined || j === undefined || i === j) continue;
        const a = nodes[i]; const b = nodes[j];
        const dx = a.x - b.x; const dy = a.y - b.y;
        const d = Math.hypot(dx, dy) || 0.01;
        const pull = (d - ideal) * 0.08;
        disp[i][0] -= (dx / d) * pull; disp[i][1] -= (dy / d) * pull;
        disp[j][0] += (dx / d) * pull; disp[j][1] += (dy / d) * pull;
      }
      nodes.forEach((node, i) => {
        const d = Math.hypot(...disp[i]) || 1;
        const lim = Math.min(d, step);
        node.x += (disp[i][0] / d) * lim;
        node.y += (disp[i][1] / d) * lim;
        node.x = Math.min(f.x + f.w - node.w / 2 - 34, Math.max(f.x + node.w / 2 + 34, node.x));
        node.y = Math.min(f.y + f.h - node.h / 2 - 26, Math.max(f.y + node.h / 2 + 30, node.y));
      });
    }
    // Final pass: separate boxes that still overlap along the axis where they overlap least.
    for (let it = 0; it < 80; it++) {
      let moved = false;
      for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
        const a = nodes[i]; const b = nodes[j];
        const dx = b.x - a.x; const dy = b.y - a.y;
        const ox = (a.w + b.w) / 2 + 36 - Math.abs(dx);
        const oy = (a.h + b.h) / 2 + 26 - Math.abs(dy);
        if (ox <= 0 || oy <= 0) continue;
        moved = true;
        if (ox < oy) { const m = (ox / 2) * (dx >= 0 ? 1 : -1); a.x -= m; b.x += m; }
        else { const m = (oy / 2) * (dy >= 0 ? 1 : -1); a.y -= m; b.y += m; }
      }
      for (const node of nodes) {
        node.x = Math.min(f.x + f.w - node.w / 2 - 20, Math.max(f.x + node.w / 2 + 20, node.x));
        node.y = Math.min(f.y + f.h - node.h / 2 - 12, Math.max(f.y + node.h / 2 + 16, node.y));
      }
      if (!moved) break;
    }
  }

  /**
   * Arrows of a quiver between placed boxes. Arrows sharing a pair of objects (either direction)
   * fan out into a lens; loops go to the side of the box away from the frame centre.
   */
  function drawQuiverArrows(ctx, placed, edges, f, styleOf, labelSize = 15) {
    const groups = new Map();
    for (const e of edges) {
      if (e.source === e.target) continue;
      const key = [e.source, e.target].sort().join("\u0000");
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(e);
    }
    const loopsAt = new Map();
    for (const e of edges) {
      const a = placed.get(e.source);
      const b = placed.get(e.target);
      if (!a || !b) continue;
      const st = styleOf(e);
      if (a === b) {
        const k = loopsAt.get(e.source) || 0;
        loopsAt.set(e.source, k + 1);
        catLoop(ctx, a, { label: st.label, color: st.color, labelColor: st.labelColor, labelSize, up: (a.y <= f.y + f.h / 2) !== (k % 2 === 1), r: 20 + 8 * Math.floor(k / 2) });
        continue;
      }
      const group = groups.get([e.source, e.target].sort().join("\u0000"));
      const i = group.indexOf(e);
      let bend = (i - (group.length - 1) / 2) * 46;
      if (e.source > e.target) bend = -bend;   // same side of the pair regardless of direction
      catArrow(ctx, a, b, { bend, label: st.label, kind: st.kind || "morphism", color: st.color, labelColor: st.labelColor, width: st.width || 1.4, labelSize });
    }
  }

  /**
   * One schema (or instance) as a category in a frame: entities are objects and foreign keys are
   * arrows; each attribute a : E → τ is written under its entity rather than drawn to a shared τ.
   */
  function drawQuiverFrame(ctx, q, f, pal) {
    panelFrame(ctx, f, pal);
    drawMath(ctx, q.name, f.x + 14, f.y - 14, 20, pal.ink, "left", "600");
    const entities = q.nodes.filter((n) => n.kind !== "type");
    const fks = q.edges.filter((e) => e.kind !== "attr");
    const attrsOf = new Map(entities.map((n) => [n.id, []]));
    for (const e of q.edges) if (e.kind === "attr") attrsOf.get(e.source)?.push(`${e.math} : ${e.target}`);
    const crowded = entities.length > 3 && f.w / entities.length < 200;
    const nodes = entities.map((meta) => {
      const node = catNode(ctx, meta.math, 0, 0, crowded ? 16 : 19);
      ctx.save();
      ctx.font = "500 11px system-ui, sans-serif";
      const lines = meta.sub ? [meta.sub] : attrsOf.get(meta.id) || [];
      const widest = Math.max(0, ...lines.map((t) => ctx.measureText(t).width));
      ctx.restore();
      node.w = Math.max(node.w, widest + 12);
      node.lines = lines;
      node.h += lines.length * 14;
      node.meta = meta;
      return node;
    });
    layoutSchemaGraph(nodes, fks, f);
    const placed = new Map(nodes.map((node) => [node.meta.id, node]));
    drawQuiverArrows(ctx, placed, fks, f, (e) => ({ label: e.math, color: pal.line, labelColor: pal.ink, width: 1.4 }));
    for (const node of nodes) {
      const top = node.y - node.h / 2;
      drawMath(ctx, node.label, node.x, top + 15, node.size, pal.ink);
      node.lines.forEach((t, i) => panelCaption(ctx, t, node.x, top + 36 + i * 14, node.meta.sub ? pal.derived : pal.muted, "center", 11, 500));
    }
    return placed;
  }

  function drawDbDiagram(ctx, step, pal) {
    const d = step.dbDiagram;
    panelCaption(ctx, d.title, 40, 26, pal.ink, "left", 16, 700);
    panelCaption(ctx, d.subtitle || "", 40, 48, pal.muted, "left", 12, 500);
    const cells = d.equations || [];
    const below = cells.length || d.arrowMap?.length;
    const top = 92;
    const bottom = below ? 372 : 576;
    const n = d.frames.length;
    const gap = n > 1 ? 110 : 0;
    // Wider frames for schemas with more entities (a mapping's two sides can differ a lot).
    const weight = d.frames.map((q) => Math.max(1.5, q.nodes.filter((x) => x.kind !== "type").length));
    const total = weight.reduce((a, b) => a + b, 0);
    let fx = 24;
    const placed = d.frames.map((q, i) => {
      const fw = ((952 - gap * (n - 1)) * weight[i]) / total;
      const frame = { x: fx, y: top, w: fw, h: bottom - top };
      fx += fw + gap;
      return drawQuiverFrame(ctx, q, frame, pal);
    });
    const midGap = n > 1 ? 24 + ((952 - gap) * weight[0]) / total + gap / 2 : 500;
    if (d.kind === "migration") {
      drawMath(ctx, d.operator || "⟹", midGap, top + (bottom - top) / 2 - 22, 22, pal.twocell);
      drawMath(ctx, "⟹", midGap, top + (bottom - top) / 2 + 6, 30, pal.twocell);
      const B = { x: 24, y: 396, w: 952, h: 182 };
      panelFrame(ctx, B, pal);
      panelCaption(ctx, "함자적 데이터 마이그레이션 진단 (Σ ⊣ Δ ⊣ Π)", B.x + 14, B.y + 18, pal.muted);
      (d.notes || []).slice(0, 5).forEach((note, i) => {
        panelCaption(ctx, note, B.x + 22, B.y + 44 + i * 24, i === 0 ? pal.ink : pal.muted, "left", 13, i === 0 ? 600 : 500);
      });
      if (cells.length) {
        const cx = B.x + 520;
        const cw = (B.w - 536) / cells.length;
        cells.forEach((c, i) => {
          const x = cx + i * cw;
          panelCaption(ctx, `${c.name} ✓`, x + 6, B.y + 18, pal.ok, "left", 12);
          drawPathPanel(ctx, c.diagram, { x: x + 4, y: B.y + 30, w: cw - 8, h: B.h - 38 }, pal, { marker: "=", markerColor: pal.ok });
        });
      }
      return;
    }
    if (d.kind === "mapping") {
      // The functor on objects: each source entity goes to its image.
      for (const [s, t] of d.objectMap || []) {
        const a = placed[0].get(s);
        const b = placed[1].get(t);
        if (a && b) catArrow(ctx, a, b, { kind: "universal", color: pal.twocell, label: "", width: 1.2 });
      }
      drawMath(ctx, d.functor, midGap, top + (bottom - top) / 2 - 24, 26, pal.twocell);
      drawMath(ctx, "⟶", midGap, top + (bottom - top) / 2, 30, pal.twocell);
      const B = { x: 24, y: 396, w: 952, h: 182 };
      panelFrame(ctx, B, pal);
      panelCaption(ctx, `외래 키·속성의 상 (${d.functor} 가 보내는 경로)`, B.x + 14, B.y + 18, pal.muted);
      const rows = d.arrowMap || [];
      const perCol = 5;
      const colW = B.w / Math.max(1, Math.ceil(rows.length / perCol));
      rows.forEach((r, i) => {
        const x = B.x + 24 + Math.floor(i / perCol) * colW;
        const y = B.y + 48 + (i % perCol) * 26;
        drawMath(ctx, `${d.functor}(${r.name}) = ${r.image}`, x, y, 17, r.kind === "attr" ? pal.muted : pal.ink, "left");
      });
      if (!rows.length) panelCaption(ctx, "외래 키와 속성이 없습니다", 500, B.y + B.h / 2, pal.muted, "center");
      return;
    }
    if (!cells.length) return;
    const B = { x: 24, y: 396, w: 952, h: 182 };
    panelFrame(ctx, B, pal);
    const w = (B.w - 20) / cells.length;
    cells.forEach((c, i) => {
      const x = B.x + 10 + i * w;
      panelCaption(ctx, `${c.name}${c.holds ? " ✓ 모든 행에서 성립" : " · 경로 등식"}`, x + 6, B.y + 16, c.holds ? pal.ok : pal.muted, "left", 12);
      drawPathPanel(ctx, c.diagram, { x: x + 4, y: B.y + 28, w: w - 8, h: B.h - 34 }, pal, { marker: "=", markerColor: pal.ok });
    });
  }

  /* ---------- ERD: the tables a schema becomes in PostgreSQL (see qnb/catdb_store.py) ---------- */

  const ERD_SQL_TYPES = { String: "text", Int: "bigint", Float: "double precision", Bool: "boolean" };
  const ERD_HEAD = 28;
  const ERD_ROW = 19;

  /** One table per entity: `id` primary key, one NOT NULL text column per foreign key, one column per attribute. */
  function erdTables(ctx, schema) {
    ctx.save();
    const tables = schema.entities.map((entity) => {
      const cols = [{ key: "PK", name: "id", type: "text" }];
      for (const [fk, [src, dst]] of Object.entries(schema.fks || {})) {
        if (src === entity) cols.push({ key: "FK", name: fk, type: "text", target: dst });
      }
      for (const [attr, [src, ty]] of Object.entries(schema.attrs || {})) {
        if (src === entity) cols.push({ key: "", name: attr, type: ERD_SQL_TYPES[ty] || ty });
      }
      ctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      const nameW = Math.max(...cols.map((c) => ctx.measureText(c.name).width));
      const typeW = Math.max(...cols.map((c) => ctx.measureText(c.type).width));
      ctx.font = "700 13px system-ui, sans-serif";
      const titleW = ctx.measureText(entity).width + 24;
      const w = Math.max(150, titleW, 30 + nameW + 18 + typeW + 12);
      return { meta: { id: entity }, entity, cols, nameW, w, h: ERD_HEAD + cols.length * ERD_ROW + 6, x: 0, y: 0 };
    });
    ctx.restore();
    return tables;
  }

  function erdRowY(t, i) {
    return t.y - t.h / 2 + ERD_HEAD + i * ERD_ROW + ERD_ROW / 2 + 2;
  }

  function drawErdTable(ctx, t, pal) {
    const left = t.x - t.w / 2;
    const top = t.y - t.h / 2;
    ctx.save();
    ctx.fillStyle = pal.bg;
    ctx.strokeStyle = pal.line;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.roundRect(left, top, t.w, t.h, 8);
    ctx.fill();
    ctx.save();
    ctx.clip();
    ctx.fillStyle = pal.frame;
    ctx.fillRect(left, top, t.w, ERD_HEAD);
    ctx.restore();
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(left, top + ERD_HEAD);
    ctx.lineTo(left + t.w, top + ERD_HEAD);
    ctx.stroke();
    ctx.restore();
    panelCaption(ctx, t.entity, t.x, top + ERD_HEAD / 2, pal.ink, "center", 13, 700);
    t.cols.forEach((c, i) => {
      const y = erdRowY(t, i);
      if (c.key) panelCaption(ctx, c.key, left + 8, y, c.key === "PK" ? pal.open : pal.twocell, "left", 10, 700);
      ctx.save();
      ctx.font = `${c.key === "PK" ? 700 : 500} 12px ui-monospace, SFMono-Regular, Menlo, monospace`;
      ctx.fillStyle = pal.ink;
      ctx.textBaseline = "middle";
      ctx.fillText(c.name, left + 30, y);
      ctx.fillStyle = pal.muted;
      ctx.textAlign = "right";
      ctx.fillText(c.type, left + t.w - 10, y);
      ctx.restore();
    });
  }

  /** Crow's-foot end marks; `dir` is the direction the line leaves the table edge at (x, y). */
  function erdEndMark(ctx, x, y, dir, many) {
    ctx.beginPath();
    if (many) {
      ctx.moveTo(x, y - 7); ctx.lineTo(x + dir * 12, y);
      ctx.moveTo(x, y + 7); ctx.lineTo(x + dir * 12, y);
      ctx.moveTo(x + dir * 17, y - 6); ctx.lineTo(x + dir * 17, y + 6);
    } else {
      ctx.moveTo(x + dir * 8, y - 6); ctx.lineTo(x + dir * 8, y + 6);
      ctx.moveTo(x + dir * 13, y - 6); ctx.lineTo(x + dir * 13, y + 6);
    }
    ctx.stroke();
  }

  /** Foreign key column `row` of `a` (many rows) → `id` of `b` (exactly one row). */
  function drawErdRelation(ctx, a, row, b, pal) {
    const ya = erdRowY(a, row);
    const yb = erdRowY(b, 0);
    let sa, sb;
    if (a === b) { sa = 1; sb = 1; }
    else if (Math.abs(a.x - b.x) < (a.w + b.w) / 2 + 24) { sa = 1; sb = 1; }   // stacked: route around the right
    else { sa = b.x > a.x ? 1 : -1; sb = -sa; }
    const xa = a.x + sa * a.w / 2;
    const xb = b.x + sb * b.w / 2;
    const reach = a === b ? 46 : sa === sb ? 46 + Math.abs(xa - xb) / 2 : Math.max(40, Math.abs(xb - xa) / 2.4);
    const c1x = sa === sb ? Math.max(xa, xb) + reach : xa + sa * reach;
    const c2x = sa === sb ? Math.max(xa, xb) + reach : xb + sb * reach;
    ctx.save();
    ctx.strokeStyle = pal.twocell;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(xa + sa * 12, ya);
    ctx.bezierCurveTo(c1x, ya, c2x, yb, xb + sb * 13, yb);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(xa, ya); ctx.lineTo(xa + sa * 12, ya);
    ctx.moveTo(xb, yb); ctx.lineTo(xb + sb * 13, yb);
    ctx.stroke();
    erdEndMark(ctx, xa, ya, sa, true);
    erdEndMark(ctx, xb, yb, sb, false);
    ctx.restore();
  }

  /** Every declared schema as an entity–relationship diagram, side by side, scaled to fit. */
  function drawErdDiagram(ctx, pal) {
    const db = catViz?.database;
    const schemas = db?.schemas || [];
    panelCaption(ctx, "ERD · 스키마가 PostgreSQL에 저장되는 테이블 구조", 40, 26, pal.ink, "left", 16, 700);
    panelCaption(ctx, "PK = id (text) · FK = 외래 키 열 (NOT NULL, 여러 행 → 대상 1행) · 나머지 = 속성 열", 40, 48, pal.muted, "left", 12, 500);
    if (!schemas.length) {
      panelCaption(ctx, "이 소스에는 schema 선언이 없습니다. 스키마를 선언하고 실행하면 ERD가 그려집니다.", 500, 300, pal.muted, "center", 14, 500);
      return;
    }
    const instancesOf = new Map();
    for (const inst of db.instances || []) {
      if (!instancesOf.has(inst.schema)) instancesOf.set(inst.schema, []);
      instancesOf.get(inst.schema).push(inst.database ? `${inst.name} → DB ${inst.database}` : inst.name);
    }
    // Size each frame from its tables, lay the frames out in a row, then scale the row into view.
    const gap = 60;
    const frames = schemas.map((schema) => {
      const tables = erdTables(ctx, schema);
      const area = tables.reduce((sum, t) => sum + (t.w + 120) * (t.h + 80), 0);
      const widest = Math.max(...tables.map((t) => t.w));
      const tallest = Math.max(...tables.map((t) => t.h));
      // A few tables end up side by side, so leave room for all of them in one row.
      const row = tables.length <= 3 ? tables.reduce((sum, t) => sum + t.w + 120, 40) : 0;
      const w = Math.max(340, widest + 160, row, Math.sqrt(area * 2));
      const h = Math.max(260, tallest + 90, area / w * 1.25);
      return { schema, tables, w, h };
    });
    const totalW = frames.reduce((sum, f) => sum + f.w, 0) + gap * (frames.length - 1);
    const totalH = Math.max(...frames.map((f) => f.h)) + 30;
    const scale = Math.min(1, 952 / totalW, 512 / totalH);
    ctx.save();
    ctx.translate(500 - (totalW * scale) / 2, 72);
    ctx.scale(scale, scale);
    let fx = 0;
    for (const fr of frames) {
      const box = { x: fx, y: 30, w: fr.w, h: fr.h };
      fx += fr.w + gap;
      panelFrame(ctx, box, pal);
      panelCaption(ctx, fr.schema.name, box.x + 12, box.y - 14, pal.ink, "left", 15, 700);
      const insts = instancesOf.get(fr.schema.name);
      if (insts?.length) panelCaption(ctx, "인스턴스: " + insts.join(", "), box.x + box.w - 12, box.y - 14, pal.muted, "right", 11, 500);
      const edges = Object.entries(fr.schema.fks || {}).map(([name, [source, target]]) => ({ name, source, target }));
      // Lay out with padded boxes so crow's feet and curves have room between tables.
      for (const t of fr.tables) { t.w += 80; t.h += 40; }
      layoutSchemaGraph(fr.tables, edges, box);
      for (const t of fr.tables) { t.w -= 80; t.h -= 40; }
      const byName = new Map(fr.tables.map((t) => [t.entity, t]));
      for (const t of fr.tables) {
        t.cols.forEach((c, i) => {
          const target = c.key === "FK" && byName.get(c.target);
          if (target) drawErdRelation(ctx, t, i, target, pal);
        });
      }
      for (const t of fr.tables) drawErdTable(ctx, t, pal);
    }
    ctx.restore();
  }

  /** Simple layered layout of one category's quiver (longest-path ranks). */
  function layoutQuiver(ctx, nodeIds, edges) {
    const succ = new Map(nodeIds.map((id) => [id, []]));
    for (const e of edges) if (e.source !== e.target && succ.has(e.source) && succ.has(e.target)) succ.get(e.source).push(e.target);
    const rank = new Map();
    const visiting = new Set();
    const depth = (id) => {
      if (rank.has(id)) return rank.get(id);
      if (visiting.has(id)) return 0;
      visiting.add(id);
      let r = 0;
      for (const [src, outs] of succ) if (outs.includes(id)) r = Math.max(r, depth(src) + 1);
      visiting.delete(id);
      rank.set(id, r);
      return r;
    };
    nodeIds.forEach(depth);
    const cols = new Map();
    for (const id of nodeIds) { const r = rank.get(id); if (!cols.has(r)) cols.set(r, []); cols.get(r).push(id); }
    const pos = new Map();
    for (const [r, ids] of cols) {
      ids.forEach((id, i) => pos.set(id, { x: r * 150, y: (i - (ids.length - 1) / 2) * 110 }));
    }
    return pos;
  }

  function drawContextDiagram(ctx, step, pal) {
    const diagram = catViz.diagram || {};
    const math = catViz.math || {};
    const cats = diagram.categories?.length ? diagram.categories : ["C"];
    // Highlight what the current line declares (proof steps keep the picture neutral).
    const highlights = new Set(step?.status === "decl" ? step.highlightEdges || [] : []);
    const mname = (kind, name) => (math[kind] && math[kind][name]) || name;

    // Frames: one per category, side by side with room between for functor arrows.
    const gap = 150;
    const frameW = Math.min(340, (900 - gap * (cats.length - 1)) / cats.length);
    const frameH = 300;
    const total = frameW * cats.length + gap * (cats.length - 1);
    const left = 500 - total / 2;
    const frames = new Map();
    cats.forEach((c, i) => frames.set(c, { x: left + i * (frameW + gap), y: 150, w: frameW, h: frameH }));

    for (const [c, f] of frames) {
      ctx.save();
      ctx.fillStyle = pal.frameFill;
      ctx.strokeStyle = pal.frame;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(f.x, f.y, f.w, f.h, 16);
      ctx.fill();
      ctx.stroke();
      ctx.restore();
      drawMath(ctx, c, f.x + 16, f.y - 18, 24, pal.ink, "left", "600");
    }

    // Objects and morphisms inside each frame.
    const placed = new Map();
    const schemaNames = new Set((catViz.database?.schemas || []).map((x) => x.name));
    for (const [c, f] of frames) {
      const ids = (diagram.nodes || []).filter((n) => n.category === c).map((n) => n.id);
      const edges = (diagram.edges || []).filter((e) => e.category === c);
      if (schemaNames.has(c) && ids.length) {
        // A database schema: box-aware force layout, like the schema view.
        const boxes = ids.map((id) => Object.assign(catNode(ctx, mname("objects", id), 0, 0, 18), { meta: { id }, lines: [] }));
        layoutSchemaGraph(boxes, edges, { x: f.x, y: f.y - 10, w: f.w, h: f.h });
        for (const box of boxes) placed.set(box.meta.id, box);
        drawQuiverArrows(ctx, placed, edges, f, (e) => {
          const hot = highlights.has(e.name);
          return { label: mname("morphisms", e.name), color: hot ? pal.changed : pal.line, labelColor: hot ? pal.changed : pal.ink, width: hot ? 2 : 1.4, kind: e.kind === "iso" ? "iso" : "morphism" };
        }, 14);
        for (const box of boxes) drawMath(ctx, box.label, box.x, box.y, box.size, pal.ink);
        continue;
      }
      const pos = layoutQuiver(ctx, ids, edges);
      const pts = [...pos.values()];
      if (!pts.length) {
        drawMath(ctx, "(대상 없음)", f.x + f.w / 2, f.y + f.h / 2, 15, pal.muted);
        continue;
      }
      const xs = pts.map((p) => p.x);
      const ys = pts.map((p) => p.y);
      const bw = Math.max(...xs) - Math.min(...xs);
      const bh = Math.max(...ys) - Math.min(...ys);
      const k = Math.min(1, (f.w - 90) / Math.max(1, bw), (f.h - 90) / Math.max(1, bh));
      const ox = f.x + f.w / 2 - ((Math.max(...xs) + Math.min(...xs)) / 2) * k;
      const oy = f.y + f.h / 2 + 10 - ((Math.max(...ys) + Math.min(...ys)) / 2) * k;
      for (const id of ids) {
        const p = pos.get(id);
        const node = (diagram.nodes || []).find((n) => n.id === id);
        const label = node?.special === "derived" ? id : mname("objects", id);
        placed.set(id, catNode(ctx, label, ox + p.x * k, oy + p.y * k, 21));
      }
      const pairCount = new Map();
      for (const e of edges) {
        const a = placed.get(e.source);
        const b = placed.get(e.target);
        if (!a || !b) continue;
        const hot = highlights.has(e.name);
        const color = hot ? pal.changed : pal.line;
        const label = mname("morphisms", e.name);
        if (a === b) {
          catLoop(ctx, a, { label, color, labelColor: hot ? pal.changed : pal.ink, labelSize: 16 });
          continue;
        }
        const key = [e.source, e.target].sort().join("\u0000");
        const n = pairCount.get(key) || 0;
        pairCount.set(key, n + 1);
        const bend = n === 0 ? 0 : (n % 2 ? 1 : -1) * Math.ceil(n / 2) * 26;
        catArrow(ctx, a, b, {
          bend, label, kind: e.kind === "iso" ? "iso" : "morphism",
          color, labelColor: hot ? pal.changed : pal.ink, width: hot ? 2.2 : 1.4, labelSize: 16,
        });
      }
      for (const id of ids) {
        const node = placed.get(id);
        if (node) drawMath(ctx, node.label, node.x, node.y, node.size, pal.ink);
      }
    }

    // Functors between frames (and endofunctors as loops above a frame).
    const frameNode = (c) => { const f = frames.get(c); return { x: f.x + f.w / 2, y: f.y + f.h / 2, w: f.w, h: f.h }; };
    const functors = catViz.functors || [];
    const adjPairs = new Map();
    for (const adj of catViz.adjunctions || []) adjPairs.set(adj.left, adj);
    const pairSeen = new Map();
    const functorMid = new Map();
    for (const fn of functors) {
      if (!frames.has(fn.src) || !frames.has(fn.dst)) continue;
      const hot = highlights.has(fn.name);
      const color = hot ? pal.changed : pal.twocell;
      const label = mname("functors", fn.name);
      if (fn.src === fn.dst) {
        const f = frames.get(fn.src);
        const n = pairSeen.get(fn.src + "↻") || 0;
        pairSeen.set(fn.src + "↻", n + 1);
        catLoop(ctx, { x: f.x + f.w / 2 + n * 60, y: f.y, w: 10, h: 0 }, { label, color, up: true, r: 24 });
        continue;
      }
      const key = [fn.src, fn.dst].sort().join("→");
      const n = pairSeen.get(key) || 0;
      pairSeen.set(key, n + 1);
      // Parallel functors fan out: first above the axis, then below, …
      const forward = cats.indexOf(fn.src) < cats.indexOf(fn.dst);
      const bendBase = (n % 2 === 0 ? 1 : -1) * (Math.floor(n / 2) * 30 + 34);
      const bend = forward ? -bendBase : bendBase;   // first functor above the axis (F over G, α ⇓)
      const a = frameNode(fn.src);
      const b = frameNode(fn.dst);
      const mid = catArrow(ctx, a, b, { bend, label, color, labelColor: color, width: hot ? 2.6 : 1.8, labelSize: 21 });
      functorMid.set(fn.name, mid);
    }
    // Adjunctions: ⊣ between the two functors.
    for (const adj of catViz.adjunctions || []) {
      const m1 = functorMid.get(adj.left);
      const m2 = functorMid.get(adj.right);
      if (!m1 || !m2) continue;
      drawMath(ctx, "⊥", (m1.cx + m2.cx) / 2, (m1.cy + m2.cy) / 2, 24, pal.twocell);
    }
    // Natural transformations: a ⇓ 2-cell between the two parallel functors.
    for (const nat of catViz.naturalTransformations || []) {
      const m1 = functorMid.get(nat.src_f);
      const m2 = functorMid.get(nat.dst_f);
      if (!m1 || !m2) continue;
      const hot = highlights.has(nat.name);
      const color = hot ? pal.changed : pal.twocell;
      const sx = m1.cx; const sy = m1.cy; const ex = m2.cx; const ey = m2.cy;
      const len = Math.hypot(ex - sx, ey - sy) || 1;
      const ux = (ex - sx) / len; const uy = (ey - sy) / len;
      const a0 = { x: sx + ux * 16, y: sy + uy * 16 };
      const a1 = { x: ex - ux * 18, y: ey - uy * 18 };
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      for (const off of [-2.4, 2.4]) {
        ctx.beginPath();
        ctx.moveTo(a0.x - uy * off, a0.y + ux * off);
        ctx.lineTo(a1.x - uy * off - ux * 4, a1.y + ux * off - uy * 4);
        ctx.stroke();
      }
      const ang = Math.atan2(uy, ux);
      for (const sgn of [-1, 1]) {
        ctx.beginPath();
        ctx.moveTo(a1.x, a1.y);
        ctx.lineTo(a1.x - 10 * Math.cos(ang + sgn * 0.6), a1.y - 10 * Math.sin(ang + sgn * 0.6));
        ctx.stroke();
      }
      ctx.restore();
      drawMath(ctx, mname("nats", nat.name), (a0.x + a1.x) / 2 + 16, (a0.y + a1.y) / 2, 20, color, "left");
    }
  }

  function drawCategoryCanvas() {
    if (catMode === "edit" && catEditor) {
      catEditor.draw();
      return;
    }
    const canvas = $("viz-cat-canvas");
    if (!canvas || !catViz?.diagram) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(300, rect.width || 480);
    const h = Math.max(240, rect.height || 300);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext("2d");
    const dark = document.documentElement.dataset.ideTheme === "dark" || document.documentElement.dataset.theme === "dark";
    const pal = catPalette(dark);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const step = catViz.steps?.[catStepIdx];
    const baseScale = Math.min(w / 1000, h / 600);
    ctx.save();
    ctx.translate(w / 2 + catPanX, h / 2 + catPanY);
    ctx.scale(baseScale * catZoom, baseScale * catZoom);
    ctx.translate(-500, -300);
    if (catMode === "erd") drawErdDiagram(ctx, pal);
    else if (catMode === "derive" && step?.inference) drawDeriveDiagram(ctx, step, pal);
    else if (catMode !== "context" && step?.dbDiagram) drawDbDiagram(ctx, step, pal);
    else if (catMode !== "context" && step?.diagram) drawCommuteDiagram(ctx, step, pal);
    else drawContextDiagram(ctx, step, pal);
    ctx.restore();
  }

  function renderCatStep(idx, options = {}) {
    if (!catViz || !catViz.steps?.length) return;
    const { scroll = true } = options;
    catStepIdx = Math.max(0, Math.min(catViz.steps.length - 1, idx));
    const step = catViz.steps[catStepIdx];
    $("viz-cat-slider").value = String(catStepIdx);
    $("viz-cat-counter").textContent = `${catStepIdx + 1} / ${catViz.steps.length}`;
    $("viz-cat-first").disabled = catStepIdx === 0;
    $("viz-cat-prev").disabled = catStepIdx === 0;
    $("viz-cat-next").disabled = catStepIdx === catViz.steps.length - 1;
    $("viz-cat-last").disabled = catStepIdx === catViz.steps.length - 1;

    const kind = step.status === "error" ? "error" : step.status === "solved" ? "solved" : "lean";
    host?.highlightLine(catContext.path, catContext.cell, step.line, kind, scroll);
    drawCategoryCanvas();

    const stepBox = $("viz-cat-step-box");
    const statusLabel = step.status === "solved" ? "✓ 가환 증명 완료" : step.status === "error" ? "✕ 타입/증명 오류" : step.status === "open" ? "등식 변형 중" : "범주 선언";
    const children = [
      (() => {
        const top = el("div", undefined, "viz-explain-top");
        top.append(
          el("span", `${step.line}행 · ${step.tactic || "선언"}`, "viz-step-pill"),
          el("span", statusLabel, "viz-step-state status-" + step.status),
        );
        return top;
      })(),
      el("pre", (step.code || "").trim(), "viz-step-code"),
      el("p", step.hint || "", "viz-step-hint" + (step.status === "error" ? " error" : "")),
    ];
    if (step.goal) {
      const gCard = el("div", undefined, "viz-goal-card");
      const targetRow = el("div", undefined, "viz-goal-target");
      targetRow.append(
        el("span", `${step.goal.dom} → ${step.goal.cod}`, "viz-case-pill"),
        el("code", step.status === "solved" ? "Q.E.D. ✓" : `${step.goal.lhs}  =  ${step.goal.rhs}`),
      );
      gCard.append(targetRow);
      children.push(gCard);
    }
    if (step.inference) {
      const card = el("div", undefined, "viz-infer-card");
      card.append(el("strong", "이전 도식 ⟹ 이후 도식"));
      for (const c of step.inference.cells || []) {
        const row = el("div", undefined, "viz-infer-row");
        row.append(el("span", c.side === "lhs" ? "좌변" : "우변", "viz-case-pill"), el("code", c.redex, "viz-infer-old"), el("span", "⟹"), el("code", c.contractum, "viz-infer-new"));
        card.append(row);
      }
      if (step.inference.note) card.append(el("small", step.inference.note));
      children.push(card);
    }
    stepBox.replaceChildren(...children);
    renderPropCalcCard($("viz-cat-calc"), step.computation);
    document.dispatchEvent(new CustomEvent("qnb:viz-step", { detail: { kind: "category", index: catStepIdx, step: catViz?.steps?.[catStepIdx], viz: catViz } }));
  }

  function renderCategoryViz(viz, context = {}) {
    stopCatPlay();
    catViz = viz;
    catContext = context;
    const target = host?.categoryTarget?.();
    if (target) {
      const txt = host.readCategorySource?.(target.path, target.cell);
      if (typeof txt === "string") catSourceText = txt;
    }
    if (catEditor) {
      catEditor.setStorageKey((context.path || "cat") + (context.cell ? "#cell" : ""));
      catEditor.syncFromText(catSourceText);
    }
    switchPane("category");

    $("viz-cat-empty").hidden = Boolean(viz);
    $("viz-cat-content").hidden = !viz;
    if (!viz) return;

    if (catMode === "edit" && !catKeepEditOnRun) {
      catMode = "derive";
      for (const key of ["derive", "commute", "context", "erd", "edit"]) {
        $("viz-cat-mode-" + key)?.classList.toggle("active", key === "derive");
      }
      if ($("viz-cat-edit-bar")) $("viz-cat-edit-bar").hidden = true;
      if ($("viz-cat-selection-bar")) $("viz-cat-selection-bar").hidden = true;
      catEditor?.setActive(false);
    }
    catKeepEditOnRun = false;

    const pipeBox = $("viz-cat-pipeline");
    if (pipeBox) {
      pipeBox.replaceChildren(...(viz.pipeline || []).map((stage) => {
        const card = el("div", undefined, "viz-pipe-stage status-" + stage.status);
        const badge = stage.status === "ok" ? "✓" : stage.status === "error" ? "✕" : "·";
        card.append(el("span", badge + " " + stage.label, "viz-pipe-title"), el("small", stage.detail || "", "viz-pipe-detail"));
        return card;
      }));
    }

    const hasSteps = Boolean(viz.steps?.length);
    const slider = $("viz-cat-slider");
    slider.max = String(Math.max(0, (viz.steps?.length || 1) - 1));
    slider.disabled = !hasSteps;
    if (hasSteps) {
      const firstProof = viz.steps.findIndex((s) => s.status !== "decl");
      renderCatStep(firstProof >= 0 ? firstProof : 0);
    } else {
      $("viz-cat-counter").textContent = "0 / 0";
      drawCategoryCanvas();
    }

    const summaryBox = $("viz-cat-summary");
    if (summaryBox) {
      const items = [];
      for (const thm of viz.theorems || []) {
        const card = el("div", undefined, "viz-decl-card");
        const row = el("div", undefined, "viz-decl-head");
        row.append(
          el("span", thm.verified ? "✓ 증명됨" : "미완", "viz-decl-kind " + (thm.verified ? "kind-theorem" : "kind-error")),
          el("strong", thm.name),
          el("span", `${thm.line}행`, "viz-decl-line"),
        );
        card.append(row, el("div", `${thm.statement}  (: ${thm.dom} → ${thm.cod} in ${thm.cat})`, "viz-decl-deps"));
        card.onclick = () => {
          const si = catViz.steps.findIndex((s) => s.line >= thm.line);
          if (si >= 0) renderCatStep(si);
        };
        items.push(card);
      }
      summaryBox.replaceChildren(...(items.length ? [el("h4", "범주론 정리 검증 목록"), ...items] : []));
    }
    renderCatDatabase(viz.database);
    if (catMigrateOpen) renderCatMigratePanel();
  }

  async function startCatEditor() {
    const starter = [
      "database main",
      "",
      "schema Domain",
      "  entity Item",
      "  attr title : Item -> String",
      "",
    ].join("\n");
    let target = host?.categoryTarget?.();
    if (!target && host?.writeOrUpdateFile) {
      const path = "/schemas/new_schema.cat";
      await host.runTask(async () => {
        await host.ensureDir("/schemas");
        await host.writeOrUpdateFile(path, starter);
        await host.refreshExplorer();
        await host.openFile(path);
      });
      target = host?.categoryTarget?.();
      catSourceText = starter;
    } else if (target) {
      catSourceText = host.readCategorySource?.(target.path, target.cell) ?? catSourceText;
    }
    switchPane("category");
    $("viz-cat-empty").hidden = true;
    $("viz-cat-content").hidden = false;
    $("viz-cat-mode-edit")?.click();
  }

  function syncCategorySource(text, context = {}, options = {}) {
    catContext = context;
    if (typeof text === "string") catSourceText = text;
    if (catEditor) {
      catEditor.setStorageKey((context.path || "cat") + (context.cell ? "#cell" : ""));
      if (!catEditor.popoverOpen) {
        catEditor.syncFromText(catSourceText);
      }
    }
    if (options.focus) {
      switchPane("category");
      $("viz-cat-empty").hidden = true;
      $("viz-cat-content").hidden = false;
      if (options.editMode || !catViz) $("viz-cat-mode-edit")?.click();
    } else if (catMode === "edit") {
      $("viz-cat-empty").hidden = true;
      $("viz-cat-content").hidden = false;
      catEditor?.draw();
    }
    if (catMigrateOpen) renderCatMigratePanel();
  }

  function renderCatSelectionBar(sel, parsed) {
    const bar = $("viz-cat-selection-bar");
    if (!bar) return;
    if (catMode !== "edit") { bar.hidden = true; return; }
    bar.hidden = false;
    if (!sel) {
      bar.replaceChildren(el("small", "단축키: V 선택 · S 새 범주 · E 대상 · F 화살표(외래키·사상·에이전트) · A 속성 · Q 등식·공리·플로 · M 함자 · 더블클릭 편집/생성 · Tab 순회 · Del 삭제", "catdb-note"));
      return;
    }
    const row = el("div", undefined, "catedit-sel-head");
    let label = "";
    const frameKind = parsed?.frames?.find((f) => f.name === sel.schema)?.kind || "schema";
    const W = {
      schema: ["스키마", "대상", "외래 키", "경로 등식", "+ 외래키 (F)", "= 등식 (Q)"],
      category: ["범주", "대상", "사상", "공리", "+ 사상 (F)", "= 공리 (Q)"],
      orchestration: ["오케스트레이션", "타입", "에이전트", "플로", "+ 에이전트 (F)", "⇢ 플로 (Q)"],
    }[frameKind];
    if (sel.kind === "schema") label = `${W[0]} ${sel.schema}`;
    else if (sel.kind === "entity") label = `${W[1]} ${sel.schema}.${sel.entity}`;
    else if (sel.kind === "fk") {
      const fk = parsed?.frames?.find((f) => f.name === sel.schema)?.fks.find((f) => f.name === sel.name);
      label = `${W[2]} ${sel.schema}.${sel.name}` + (frameKind === "orchestration" && fk ? `  =  ${fk.executor}` : "");
    }
    else if (sel.kind === "attr") label = `속성 ${sel.schema}.${sel.name}`;
    else if (sel.kind === "equation") label = `${W[3]} ${sel.schema}.${sel.name}`;
    else if (sel.kind === "mapping") label = parsed?.functors?.some((f) => f.name === sel.mapping) ? `함자 ${sel.mapping}` : `함자 매핑 ${sel.mapping}`;

    row.append(el("strong", label));
    if (sel.kind !== "mapping") {
      const editBtn = el("button", "편집 (↵)", "catdb-btn");
      editBtn.type = "button";
      editBtn.onclick = () => catEditor?.editSelectionPopover();
      row.append(editBtn);
    }
    if (sel.kind === "entity") {
      const fkBtn = el("button", W[4], "catdb-btn");
      fkBtn.type = "button";
      fkBtn.onclick = () => {
        if (!catEditor) return;
        catEditor.fkPendingSrc = { schema: sel.schema, entity: sel.entity };
        catEditor.setTool("fk");
        catEditor.showToast(`${W[2]} 출발: ${sel.entity} · 도착을 선택하세요.`);
      };
      const attrBtn = el("button", "+ 속성 (A)", "catdb-btn");
      attrBtn.type = "button";
      attrBtn.onclick = () => {
        const node = catEditor?.scene.entityNodes.get(`${sel.schema}.${sel.entity}`);
        catEditor?.promptAddAttr(sel.schema, sel.entity, node?.x || 400, node?.y || 260);
      };
      const eqBtn = el("button", W[5], "catdb-btn");
      eqBtn.type = "button";
      eqBtn.onclick = () => catEditor?.startEqBuilder(sel.schema, sel.entity);
      row.append(fkBtn, ...(frameKind === "schema" ? [attrBtn] : []), eqBtn);
    }
    const delBtn = el("button", "삭제 (Del)", "catdb-btn danger");
    delBtn.type = "button";
    delBtn.onclick = () => catEditor?.deleteSelection();
    row.append(delBtn);

    const children = [row];
    if (sel.kind === "mapping" && parsed) {
      const mp = parsed.mappings.find((m) => m.name === sel.mapping);
      const srcSc = mp && parsed.schemas.find((s) => s.name === mp.source);
      const tgtSc = mp && parsed.schemas.find((s) => s.name === mp.target);
      if (mp && srcSc && tgtSc) {
        const grid = el("div", undefined, "catedit-map-grid");
        const entMap = new Map(mp.entities.map((e) => [e.src, e.dst]));
        for (const ent of srcSc.entities) {
          const r = el("div", undefined, "catedit-map-row");
          const selEl = document.createElement("select");
          for (const te of tgtSc.entities) {
            const o = document.createElement("option");
            o.value = te; o.textContent = te;
            if ((entMap.get(ent) || (tgtSc.entities.includes(ent) ? ent : "")) === te) o.selected = true;
            selEl.append(o);
          }
          selEl.onchange = () => catEditor?.applyMutation({
            type: "setMappingEntity", mapping: mp.name, source: mp.source, target: mp.target, srcEntity: ent, dstEntity: selEl.value,
          });
          r.append(el("code", `entity ${ent} →`), selEl);
          grid.append(r);
        }
        for (const [kind, items, existing] of [
          ["fk", srcSc.fks, new Map(mp.fks.map((f) => [f.name, f.expr]))],
          ["attr", srcSc.attrs, new Map(mp.attrs.map((a) => [a.name, a.expr]))],
        ]) {
          for (const it of items) {
            const r = el("div", undefined, "catedit-map-row");
            const inp = document.createElement("input");
            inp.type = "text";
            inp.spellcheck = false;
            inp.value = existing.get(it.name) ?? it.name;
            inp.placeholder = "경로 (예: title ∘ worksIn)";
            const save = el("button", "적용", "catdb-btn");
            save.type = "button";
            save.onclick = () => catEditor?.applyMutation({
              type: "setMappingArrow", mapping: mp.name, kind, key: it.name, pathText: inp.value,
            });
            const pick = el("button", "2D 클릭 지정", "catdb-btn");
            pick.type = "button";
            pick.onclick = () => catEditor?.startMapPathBuilder(mp.name, kind, it.name);
            r.append(el("code", `${kind} ${it.name} →`), inp, save, pick);
            grid.append(r);
          }
        }
        children.push(grid);
      }
    }
    bar.replaceChildren(...children);
  }

  function toggleCatMigratePanel(forceOpen = null, preset = {}) {
    catMigrateOpen = forceOpen === null ? !catMigrateOpen : Boolean(forceOpen);
    const panel = $("viz-cat-migrate-panel");
    if (!panel) return;
    panel.hidden = !catMigrateOpen;
    if (catMigrateOpen) renderCatMigratePanel(preset);
  }

  async function refreshCatStoreCache() {
    try {
      const data = await host.api("catdb");
      catStoreCache = data;
    } catch {
      catStoreCache = null;
    }
  }

  async function renderCatMigratePanel(preset = {}) {
    const panel = $("viz-cat-migrate-panel");
    if (!panel || !catMigrateOpen) return;
    if (!catStoreCache) await refreshCatStoreCache();

    const parsed = window.QNBCatEdit ? window.QNBCatEdit.parseSource(catEditor?.getText?.() ?? catSourceText) : { databases: [], schemas: [], mappings: [], instances: [] };
    panel.replaceChildren();
    const head = el("div", undefined, "catdb-mig-head");
    head.append(el("h4", "함자적 데이터 마이그레이션 (Σ ⊣ Δ ⊣ Π)"));
    const closeBtn = el("button", "닫기", "catdb-btn");
    closeBtn.type = "button";
    closeBtn.onclick = () => toggleCatMigratePanel(false);
    head.append(closeBtn);
    panel.append(head);

    const form = el("div", undefined, "catdb-mig-form");
    const srcSelect = document.createElement("select");
    const srcChoices = [];
    for (const inst of parsed.instances || []) {
      srcChoices.push({ value: `mem:${inst.name}`, label: `${inst.name} : ${inst.schema} (현재 코드)`, db: "", name: inst.name, schema: inst.schema });
    }
    for (const db of catStoreCache?.databases || []) {
      for (const inst of db.instances || []) {
        srcChoices.push({ value: `db:${db.name}:${inst.name}`, label: `${db.name}.${inst.name} : ${inst.schema} (PostgreSQL)`, db: db.name, name: inst.name, schema: inst.schema });
      }
    }
    for (const ch of srcChoices) {
      const o = document.createElement("option");
      o.value = ch.value; o.textContent = ch.label;
      srcSelect.append(o);
    }
    if (!srcChoices.length) {
      const o = document.createElement("option");
      o.value = ""; o.textContent = "(원본 인스턴스 없음 — instance를 선언하거나 DB에 저장하세요)";
      srcSelect.append(o);
    }

    const opSelect = document.createElement("select");
    for (const [val, lbl] of [
      ["delta", "Δ_F · 당김 (투영 · 경로 합성)"],
      ["sigma", "Σ_F · 왼쪽 칸 확장 (Chase · Skolem 채움)"],
      ["pi", "Π_F · 오른쪽 칸 확장 (곱 · 동등 조인)"],
      ["sigma_delta", "Σ_G ∘ Δ_F · 스팬 이주 (당긴 뒤 확장)"],
      ["pi_delta", "Π_G ∘ Δ_F · 스팬 조인 이주 (당긴 뒤 곱)"],
    ]) {
      const o = document.createElement("option");
      o.value = val; o.textContent = lbl;
      opSelect.append(o);
    }

    const mp1Select = document.createElement("select");
    const mp2Select = document.createElement("select");
    for (const mp of parsed.mappings || []) {
      const txt = `${mp.name} : ${mp.source} → ${mp.target}`;
      const o1 = document.createElement("option");
      o1.value = mp.name; o1.textContent = txt;
      if (preset.mapping && preset.mapping === mp.name) o1.selected = true;
      mp1Select.append(o1);
      const o2 = document.createElement("option");
      o2.value = mp.name; o2.textContent = txt;
      mp2Select.append(o2);
    }
    if (!(parsed.mappings || []).length) {
      for (const sel of [mp1Select, mp2Select]) {
        const o = document.createElement("option");
        o.value = ""; o.textContent = "(먼저 mapping을 선언하세요)";
        sel.append(o);
      }
    }
    if (preset.mapping) opSelect.value = "sigma";

    const tgtDbInput = document.createElement("input");
    tgtDbInput.type = "text";
    tgtDbInput.placeholder = "저장할 DB (예: hr)";
    tgtDbInput.value = parsed.databases?.[0]?.name || catStoreCache?.databases?.[0]?.name || "";

    const tgtInstInput = document.createElement("input");
    tgtInstInput.type = "text";
    tgtInstInput.placeholder = "대상 인스턴스 이름 (비우면 제자리 갱신)";

    const mp2Wrap = el("label", "두 번째 함자 G ");
    mp2Wrap.append(mp2Select);
    const syncComposite = () => { mp2Wrap.hidden = !["sigma_delta", "pi_delta"].includes(opSelect.value); };
    opSelect.onchange = syncComposite;
    syncComposite();

    const field = (lbl, ctrl) => {
      const l = el("label", lbl);
      l.append(ctrl);
      return l;
    };
    form.append(
      field("원본 인스턴스 I", srcSelect),
      field("함자 연산자", opSelect),
      field("매핑 함자 F", mp1Select),
      mp2Wrap,
      field("대상 데이터베이스", tgtDbInput),
      field("대상 인스턴스 이름", tgtInstInput),
    );
    panel.append(form);

    const buildPayload = (dryRun) => {
      const choice = srcChoices.find((c) => c.value === srcSelect.value);
      if (!choice) return { error: "원본 인스턴스를 선택하세요." };
      if (!mp1Select.value) return { error: "매핑 함자 F를 선택하세요." };
      const steps = opSelect.value === "sigma_delta"
        ? [{ op: "delta", mapping: mp1Select.value }, { op: "sigma", mapping: mp2Select.value }]
        : opSelect.value === "pi_delta"
          ? [{ op: "delta", mapping: mp1Select.value }, { op: "pi", mapping: mp2Select.value }]
          : [{ op: opSelect.value, mapping: mp1Select.value }];
      return {
        source: catEditor?.getText?.() ?? catSourceText,
        sourceDatabase: choice.db,
        sourceInstance: choice.name,
        targetDatabase: tgtDbInput.value.trim(),
        targetInstance: tgtInstInput.value.trim() || choice.name,
        steps,
        dryRun,
      };
    };

    const btnRow = el("div", undefined, "catdb-mig-actions");
    const dryBtn = el("button", "🔍 미리 보기 (Dry-Run)", "catdb-btn");
    dryBtn.type = "button";
    const applyBtn = el("button", "⚡ DB에 마이그레이션 적용", "catdb-btn primary");
    applyBtn.type = "button";
    const emitBtn = el("button", "📝 .cat 코드에 추가", "catdb-btn");
    emitBtn.type = "button";

    const outBox = el("div", undefined, "catdb-mig-result");

    const runApi = async (dryRun) => {
      const body = buildPayload(dryRun);
      if (body.error) { outBox.replaceChildren(el("small", body.error, "catdb-note error")); return; }
      if (!dryRun && !body.targetDatabase) {
        outBox.replaceChildren(el("small", "DB에 반영하려면 대상 데이터베이스 이름을 입력하세요.", "catdb-note error"));
        return;
      }
      outBox.replaceChildren(el("small", dryRun ? "함자 계산 및 검증 중…" : "PostgreSQL에 원자적 반영 중…", "catdb-note"));
      try {
        const res = await host.api("catdb/migrate", body);
        catMigrateResult = res;
        renderMigrateResult(outBox, res);
        if (!dryRun) {
          await refreshCatStoreCache();
          const storeBox = $("viz-cat-db")?.querySelector(".catdb-store");
          if (storeBox) loadCatdbStore(storeBox);
        }
      } catch (err) {
        outBox.replaceChildren(el("small", err.message, "catdb-note error"));
      }
    };

    dryBtn.onclick = () => runApi(true);
    applyBtn.onclick = () => runApi(false);
    emitBtn.onclick = () => {
      const choice = srcChoices.find((c) => c.value === srcSelect.value);
      if (!choice || !mp1Select.value) {
        outBox.replaceChildren(el("small", "원본 인스턴스와 매핑을 먼저 선택하세요.", "catdb-note error"));
        return;
      }
      const srcRef = choice.db ? `${choice.db}.${choice.name}` : choice.name;
      const dstName = tgtInstInput.value.trim();
      const opExpr = opSelect.value === "sigma_delta"
        ? `sigma ${mp2Select.value} ∘ delta ${mp1Select.value}`
        : opSelect.value === "pi_delta"
          ? `pi ${mp2Select.value} ∘ delta ${mp1Select.value}`
          : `${opSelect.value} ${mp1Select.value}`;
      const dbName = tgtDbInput.value.trim();
      const stmt = `migrate ${srcRef}${dstName && dstName !== choice.name ? " to " + dstName : ""} using ${opExpr}${dbName ? " in " + dbName : ""}`;
      catEditor?.applyMutation({ type: "addMigrationStatement", statement: stmt, database: dbName });
      outBox.replaceChildren(el("small", `추가됨: ${stmt}`, "catdb-note"));
    };

    btnRow.append(dryBtn, applyBtn, emitBtn);
    panel.append(btnRow, outBox);
    if (catMigrateResult) renderMigrateResult(outBox, catMigrateResult);
  }

  function renderMigrateResult(box, res) {
    const rep = res.report || {};
    const adj = rep.adjunction || {};
    const items = [];
    const summary = el("div", undefined, "catdb-mig-summary");
    summary.append(
      el("strong", `${rep.operator} : ${rep.sourceSchema} → ${rep.targetSchema}`),
      el("span", res.dryRun ? "미리 보기(Dry-Run)" : `✓ ${res.targetDatabase}.${res.targetInstance} 반영됨`, "catdb-badge" + (res.dryRun ? "" : " saved")),
    );
    items.push(summary);
    const meta = [];
    meta.push(`행 수: ${rep.sourceTotal} → ${rep.targetTotal}`);
    if (adj.law) meta.push(adj.law);
    if (adj.lossless) meta.push("✓ 무손실 왕복 동형");
    if (adj.skolemCount) meta.push(`Skolem 생성 ${adj.skolemCount}개`);
    if (adj.mergedRows) meta.push(`동치 병합 ${adj.mergedRows}행`);
    if (adj.filteredCount) meta.push(`조인/제약 필터 ${adj.filteredCount}행`);
    if (adj.multipliedCount) meta.push(`곱 확장 +${adj.multipliedCount}행`);
    if (!rep.functoriality?.preserved) meta.push("⚠ 일부 원시 경로 등식은 행 검사로 검증");
    items.push(el("div", meta.join(" · "), "catdb-note"));
    for (const w of rep.functoriality?.warnings || []) items.push(el("div", w, "viz-decl-deps"));
    for (const t of res.tables || []) items.push(catdbTable(t));
    box.replaceChildren(...items);
  }

  // ---------- categorical databases (schema = category, instance = functor to Set) ----------

  function catdbCell(value) {
    if (value === null || value === undefined) return el("td", "null", "catdb-null");
    return el("td", typeof value === "string" ? value : JSON.stringify(value));
  }

  function catdbTable(table) {
    const wrap = el("div", undefined, "catdb-table-wrap");
    const caption = el("div", undefined, "catdb-table-caption");
    caption.append(el("strong", table.entity), el("small", `${table.total}행`));
    const grid = el("table", undefined, "catdb-table");
    const head = el("tr");
    head.append(el("th", "id"));
    for (const col of table.columns) {
      const th = el("th", col.name);
      th.append(el("small", col.kind === "fk" ? ` → ${col.target}` : ` : ${col.type}`));
      head.append(th);
    }
    const thead = el("thead");
    thead.append(head);
    const tbody = el("tbody");
    for (const row of table.rows) {
      const tr = el("tr");
      row.forEach((value, i) => tr.append(i === 0 ? el("th", value) : catdbCell(value)));
      tbody.append(tr);
    }
    grid.append(thead, tbody);
    wrap.append(caption, grid);
    if (table.total > table.rows.length) wrap.append(el("small", `처음 ${table.rows.length}행만 표시`, "catdb-note"));
    return wrap;
  }

  function renderCatDatabase(db) {
    const box = $("viz-cat-db");
    if (!box) return;
    box.hidden = !db;
    if (!db) { box.replaceChildren(); return; }
    const children = [el("h4", "범주형 데이터베이스")];
    for (const schema of db.schemas || []) {
      const card = el("div", undefined, "viz-decl-card catdb-schema");
      const head = el("div", undefined, "viz-decl-head");
      head.append(el("span", "schema", "viz-decl-kind"), el("strong", schema.name),
        el("span", `entity ${schema.entities.length} · fk ${Object.keys(schema.fks).length} · eq ${schema.equations.length}`, "viz-decl-line"));
      card.append(head);
      for (const eq of schema.equations) card.append(el("div", `${eq.name} : ${eq.text}`, "viz-decl-deps"));
      children.push(card);
    }
    for (const mapping of db.mappings || []) {
      const card = el("div", undefined, "viz-decl-card");
      const head = el("div", undefined, "viz-decl-head");
      head.append(el("span", "mapping", "viz-decl-kind"), el("strong", `${mapping.name} : ${mapping.source} → ${mapping.target}`));
      card.append(head);
      for (const warn of mapping.warnings || []) card.append(el("div", warn, "viz-decl-deps"));
      children.push(card);
    }
    const stored = new Map((db.persisted || []).map((p) => [p.database + "/" + p.instance, p]));
    for (const inst of db.instances || []) {
      const card = el("div", undefined, "viz-decl-card catdb-instance");
      const head = el("div", undefined, "viz-decl-head");
      const saved = Boolean(inst.database) && stored.has(inst.database + "/" + inst.name);
      head.append(el("span", "instance", "viz-decl-kind"), el("strong", `${inst.name} : ${inst.schema}`), el("span", inst.origin, "viz-decl-line"));
      if (inst.database) {
        head.append(el("span", saved ? `✓ ${inst.database} 저장됨` : `→ ${inst.database} (미반영)`, "catdb-badge" + (saved ? " saved" : "")));
      }
      card.onclick = () => host?.highlightLine(catContext.path, catContext.cell, inst.line, "lean", true);
      card.append(head, ...inst.tables.map(catdbTable));
      children.push(card);
    }
    const drops = (db.persisted || []).filter((p) => p.op === "drop");
    for (const d of drops) children.push(el("div", `${d.database}.${d.instance} ${d.existed ? "삭제됨" : "(저장된 테이블 없음)"}`, "catdb-note"));
    const storeBox = el("div", undefined, "catdb-store");
    const btnBar = el("div", undefined, "catdb-store-actions");
    const browse = el("button", "저장소 보기", "catdb-btn");
    browse.type = "button";
    browse.onclick = () => loadCatdbStore(storeBox);
    const migBtn = el("button", "⇄ 함자적 마이그레이션 스튜디오", "catdb-btn");
    migBtn.type = "button";
    migBtn.onclick = () => toggleCatMigratePanel(true);
    btnBar.append(browse, migBtn);
    children.push(btnBar, storeBox);
    box.replaceChildren(...children);
  }

  async function loadCatdbStore(box) {
    box.replaceChildren(el("small", "불러오는 중…", "catdb-note"));
    let data;
    try {
      data = await host.api("catdb");
      catStoreCache = data;
    } catch (error) {
      box.replaceChildren(el("small", error.message, "catdb-note error"));
      return;
    }
    if (!data.configured) {
      box.replaceChildren(el("small", "지정된 범주형 데이터베이스(QNB_CATDB_DSN)가 없습니다.", "catdb-note"));
      return;
    }
    if (!data.databases.length) {
      box.replaceChildren(el("small", "저장된 인스턴스가 없습니다. `database hr` 후 `instance I : S in hr`로 저장하세요.", "catdb-note"));
      return;
    }
    const items = [];
    for (const db of data.databases) {
      items.push(el("div", `${db.name} (${db.namespace})`, "catdb-store-db"));
      for (const inst of db.instances) {
        const row = el("div", undefined, "catdb-store-row");
        const counts = Object.entries(inst.rowCounts).map(([e, n]) => `${e} ${n}`).join(" · ");
        row.append(el("strong", `${inst.name} : ${inst.schema}`), el("small", counts));
        const status = el("small", "", "catdb-note");
        const check = el("button", "무결성 검사", "catdb-btn");
        check.type = "button";
        check.onclick = async () => {
          try {
            const res = await host.api("catdb/check?" + new URLSearchParams({ database: db.name, instance: inst.name }));
            status.textContent = res.ok ? "✓ 모든 경로 등식 성립"
              : "✕ " + res.violations.slice(0, 3).map((v) => `${v.entity} ${v.row} · ${v.equation} (${v.lhs} ≠ ${v.rhs})`).join(", ");
          } catch (error) { status.textContent = error.message; }
        };
        row.append(check);
        const pull = el("button", "스키마 가져오기", "catdb-btn");
        pull.type = "button";
        pull.onclick = () => {
          if (inst.definition && catEditor) {
            catEditor.applyMutation({ type: "importSchemaJson", definition: inst.definition });
            $("viz-cat-mode-edit")?.click();
          }
        };
        row.append(pull);
        if (data.canManage) {
          const drop = el("button", "삭제", "catdb-btn danger");
          drop.type = "button";
          drop.onclick = async () => {
            if (!confirm(`${db.name}의 인스턴스 ${inst.name} 테이블을 삭제할까요?`)) return;
            try { await host.api("catdb/drop", { database: db.name, instance: inst.name }); loadCatdbStore(box); }
            catch (error) { status.textContent = error.message; }
          };
          row.append(drop);
        }
        row.append(status);
        items.push(row);
      }
      if (db.migrations?.length) {
        items.push(el("small", `마이그레이션 이력 (${db.migrations.length}건)`, "catdb-note"));
        for (const m of db.migrations.slice(0, 8)) {
          const mr = el("div", undefined, "catdb-store-row catdb-mig-history");
          mr.append(
            el("code", m.operator),
            el("span", `${m.sourceDatabase ? m.sourceDatabase + "." : ""}${m.sourceInstance} (${m.sourceSchema}) → ${m.targetInstance} (${m.targetSchema})`),
            el("small", (m.createdAt || "").slice(0, 19).replace("T", " "), "catdb-note"),
          );
          items.push(mr);
        }
      }
    }
    box.replaceChildren(...items);
  }

  function showExecutionResult(viz, context = {}) {
    if (!viz) return;
    if (viz.kind === "lean4") renderLeanViz(viz, context);
    else if (viz.kind === "category") renderCategoryViz(viz, context);
    else if (["python", "cpp", "java", "rust"].includes(viz.kind)) renderPythonViz(viz, context);
  }

  function _findMatchingStepIndex(steps, line) {
    let idx = steps.findIndex((s) => s.line === line);
    if (idx >= 0) return idx;
    idx = steps.findIndex((s) => s.line <= line && line <= (s.endLine || s.line));
    if (idx >= 0) return idx;
    for (let i = steps.length - 1; i >= 0; i--) {
      if (steps[i].line <= line) return i;
    }
    return -1;
  }

  function syncLeanCursor(path, cell, line, _col = null, force = false) {
    if (!leanViz || leanTimer || !leanViz.steps?.length) return;
    if (leanContext.path !== path || leanContext.cell !== cell) return;
    const idx = _findMatchingStepIndex(leanViz.steps, line);
    if (idx >= 0 && (force || idx !== leanStepIdx)) {
      renderLeanStep(idx, { scroll: false });
    }
  }

  function syncCategoryCursor(path, cell, line, _col = null, force = false) {
    if (!catViz || catTimer || !catViz.steps?.length) return;
    if (catContext.path !== path || catContext.cell !== cell) return;
    const idx = _findMatchingStepIndex(catViz.steps, line);
    if (idx >= 0 && (force || idx !== catStepIdx)) {
      renderCatStep(idx, { scroll: false });
    }
  }

  function syncCodeCursor(path, cell, line, _col = null, force = false) {
    if (!pyViz || pyTimer || !pyViz.steps?.length) return;
    if (pyContext.cell && pyContext.cell !== cell) return;
    if (!pyContext.cell && cell) return;
    const norm = (p) => (p || "").startsWith("/") ? p : "/" + (p || "");
    const targetFile = norm(path || pyContext.path || pyViz.primaryFile);
    const cursorKey = `${targetFile}:${cell ? "cell" : "file"}:${line}`;
    if (!force && cursorKey === lastCodeCursorKey) return;
    lastCodeCursorKey = cursorKey;
    const visits = [];
    pyViz.steps.forEach((s, i) => {
      if (s.line === line && norm(s.file || pyViz.primaryFile) === targetFile) visits.push(i);
    });
    if (!visits.length) return;
    if (visits.includes(pyStepIdx) && !force) {
      renderLineVisits(pyViz.steps[pyStepIdx]);
      return;
    }
    const nextIdx = visits.find((i) => i >= pyStepIdx) ?? visits[0];
    renderPyStep(nextIdx, { scroll: false });
  }

  function setParallelJobs(jobs = []) {
    const badge = $("viz-parallel-badge");
    if (!badge) return;
    const count = Array.isArray(jobs) ? jobs.length : 0;
    badge.hidden = count === 0;
    if (count > 0) {
      badge.textContent = `⚡ 병렬 ${count}건`;
      badge.title = jobs.join(" · ");
    }
  }

  /* .plot files: coordinate systems drawn entirely in the browser. */
  function showPlot(text, context = {}, { focus = true } = {}) {
    window.QNBPlot?.show(text, context);
    if (focus && activePane !== "plot") switchPane("plot");
  }

  function showOrch(text, context = {}, { focus = true, register = false } = {}) {
    const done = window.QNBOrch?.show(text, context, { register });
    if (focus && activePane !== "orch") switchPane("orch");
    return done;
  }

  function syncOrchCursor(path, line) {
    window.QNBOrch?.highlightLine(path, line);
  }

  function syncPlotCursor(path, line) {
    window.QNBPlot?.highlightLine(path, line);
  }

  /* Tutorials: jump the visualizer to the first step (after `from`) that passes `test`. */
  function jumpToStep(kind, test, from = 0) {
    const pane = kind === "lean4" ? "lean" : kind === "category" ? "category" : "python";
    const viz = pane === "lean" ? leanViz : pane === "category" ? catViz : pyViz;
    const steps = viz?.steps || [];
    for (let i = Math.max(0, from); i < steps.length; i++) {
      if (!test(steps[i], i)) continue;
      if (pane === "lean") { stopLeanPlay(); renderLeanStep(i); }
      else if (pane === "category") { stopCatPlay(); renderCatStep(i); }
      else { stopPyPlay(); renderPyStep(i); }
      return i;
    }
    return -1;
  }

  function setStructMode(mode) {
    $(mode === "graph" ? "viz-struct-mode-graph" : "viz-struct-mode-structure")?.click();
  }

  return {
    init,
    jumpToStep,
    setStructMode,
    showPlot,
    syncPlotCursor,
    showOrch,
    syncOrchCursor,
    showExecutionResult,
    syncCategorySource,
    syncLeanCursor,
    syncCategoryCursor,
    syncCodeCursor,
    setParallelJobs,
    switchPane,
    setStudioVisible,
    analyzeProject,
  };
})();
