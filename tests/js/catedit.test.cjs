// node tests/js/catedit.test.cjs — 2D category/schema/functor editor AST mutations & hit-testing tests.
const assert = require("node:assert/strict");
global.window = {};
require("../../qnb/static/catedit.js");
const CE = window.QNBCatEdit;

const BASE = [
  "-- header comment",
  "database hr",
  "",
  "schema Emp",
  "  entity Employee, Department",
  "  fk manager : Employee -> Employee",
  "  fk worksIn : Employee -> Department",
  "  attr name : Employee -> String",
  "  attr title : Department -> String",
  "  eq bossDept : worksIn ∘ manager = worksIn",
  "",
  "instance I : Emp in hr",
  '  Department d1 { title = "Math -- x" }',
  '  Employee e1 { name = "Noether", manager = e1, worksIn = d1 }',
  "",
  "theorem keepProof : worksIn ∘ manager = worksIn by",
  "  rw [Emp.bossDept]",
  "  rfl",
  "",
].join("\n");

// 1. parseSource preserves blocks and comments inside quotes
const parsed = CE.parseSource(BASE);
assert.equal(parsed.databases.length, 1);
assert.equal(parsed.databases[0].name, "hr");
assert.equal(parsed.schemas.length, 1);
const emp = parsed.schemas[0];
assert.deepEqual(emp.entities, ["Employee", "Department"]);
assert.equal(emp.fks.length, 2);
assert.equal(emp.attrs.length, 2);
assert.equal(emp.equations.length, 1);
assert.equal(emp.equations[0].entity, "Employee");
assert.deepEqual(emp.equations[0].lhs, ["manager", "worksIn"]);
assert.equal(parsed.instances[0].rows.length, 2);

// 2. addSchema + addEntity + renameEntity cascades to fk, attr, eq, mapping, and literal instance rows
let res = CE.mutate(BASE, { type: "addSchema", name: "Roster", entity: "Person" });
assert.ok(!res.error);
assert.ok(res.text.includes("schema Roster\n  entity Person"));

res = CE.mutate(res.text, { type: "addMapping", name: "R", source: "Roster", target: "Emp" });
assert.ok(!res.error);
res = CE.mutate(res.text, {
  type: "setMappingEntity",
  mapping: "R",
  source: "Roster",
  target: "Emp",
  srcEntity: "Person",
  dstEntity: "Employee",
});
assert.ok(!res.error);
res = CE.mutate(res.text, { type: "addAttr", schema: "Roster", entity: "Person", name: "dept", attrType: "String" });
assert.ok(!res.error);
res = CE.mutate(res.text, { type: "setMappingArrow", mapping: "R", kind: "attr", key: "dept", pathText: "title ∘ worksIn" });
assert.ok(!res.error, res.error);

res = CE.mutate(res.text, { type: "renameEntity", schema: "Emp", entity: "Employee", newName: "Staff" });
assert.ok(!res.error, res.error);
assert.ok(res.text.includes("entity Staff, Department"));
assert.ok(res.text.includes("fk manager : Staff -> Staff"));
assert.ok(res.text.includes("entity Person -> Staff"));
assert.ok(res.text.includes('  Staff e1 { name = "Noether"'));
assert.ok(res.text.includes("theorem keepProof : worksIn ∘ manager = worksIn by"), "preserves unrelated theorem");

// 3. renameSchema updates mapping + instance + theorem axiom prefix
res = CE.mutate(res.text, { type: "renameSchema", schema: "Emp", newName: "Company" });
assert.ok(!res.error, res.error);
assert.ok(res.text.includes("schema Company"));
assert.ok(res.text.includes("mapping R : Roster -> Company"));
assert.ok(res.text.includes("instance I : Company in hr"));
assert.ok(res.text.includes("rw [Company.bossDept]"));

// 4. addFk, updateFk, addAttr, updateAttr, addEquation, delete cascades
res = CE.mutate(res.text, { type: "addEntity", schema: "Company", name: "Team" });
assert.ok(!res.error);
res = CE.mutate(res.text, { type: "addFk", schema: "Company", name: "team", src: "Staff", dst: "Team" });
assert.ok(!res.error);
res = CE.mutate(res.text, { type: "updateFk", schema: "Company", name: "worksIn", newName: "deptOf" });
assert.ok(!res.error);
assert.ok(res.text.includes("eq bossDept : deptOf ∘ manager = deptOf"));
assert.ok(res.text.includes("attr dept -> title ∘ deptOf"));

// Single-entity schema cannot delete its only entity
const singleErr = CE.mutate(res.text, { type: "deleteEntity", schema: "Roster", entity: "Person" });
assert.ok(singleErr.error);

// Deleting Team cascades to removing fk `team`
res = CE.mutate(res.text, { type: "deleteEntity", schema: "Company", entity: "Team" });
assert.ok(!res.error);
assert.ok(!res.text.includes("fk team :"));

// Equation validation rejects mismatched codomain
const badEq = CE.validateEquation(CE.parseSource(res.text).schemas[0], "manager", "deptOf");
assert.equal(badEq.valid, false);
const goodEq = CE.validateEquation(CE.parseSource(res.text).schemas[0], "deptOf ∘ manager", "deptOf");
assert.equal(goodEq.valid, true);
assert.equal(goodEq.entity, "Staff");

// 5. cloneSchemaForEvolution & importSchemaJson & addMigrationStatement
res = CE.mutate(res.text, { type: "cloneSchemaForEvolution", schema: "Company" });
assert.ok(!res.error, res.error);
assert.equal(res.newSchema, "Company_v2");
assert.equal(res.newMapping, "Evolve_Company");
assert.ok(res.text.includes("mapping Evolve_Company : Company -> Company_v2"));

res = CE.mutate(res.text, {
  type: "importSchemaJson",
  definition: {
    name: "Imported",
    entities: ["Node"],
    fks: { next: ["Node", "Node"] },
    attrs: { label: ["Node", "String"] },
    equations: [{ name: "idem", entity: "Node", lhs: ["next", "next"], rhs: ["next"], text: "next ∘ next = next" }],
  },
});
assert.ok(!res.error);
assert.ok(res.text.includes("schema Imported"));
assert.ok(res.text.includes("eq idem : next ∘ next = next"));

res = CE.mutate(res.text, {
  type: "addMigrationStatement",
  database: "hr",
  statement: "migrate hr.I using sigma Evolve_Company",
});
assert.ok(res.text.includes("migrate hr.I using sigma Evolve_Company"));

// 6. 2D Scene geometry & hit-testing (entity, port, curved FK, self-loop, buttons, equation, mapping arrow)
const sceneParsed = CE.parseSource(res.text);
const scene = CE.buildScene(sceneParsed, {});
const staffNode = scene.entityNodes.get("Company.Staff");
assert.ok(staffNode);

let hit = CE.hitTestScene(scene, staffNode.x, staffNode.y - staffNode.h / 2 + 16);
assert.equal(hit.kind, "entity");
assert.equal(hit.entity, "Staff");

const attrBox = staffNode.attrs[0].box;
hit = CE.hitTestScene(scene, attrBox.x + 12, attrBox.y + 6);
assert.equal(hit.kind, "attr");
assert.equal(hit.name, "name");

const rightPort = staffNode.ports.find((p) => p.side === "right");
hit = CE.hitTestScene(scene, rightPort.x, rightPort.y);
assert.equal(hit.kind, "port");
assert.equal(hit.entity, "Staff");

const compFrame = scene.schemas.find((s) => s.schema.name === "Company").frame;
hit = CE.hitTestScene(scene, compFrame.addEntityBtn.x + 10, compFrame.addEntityBtn.y + 8);
assert.equal(hit.kind, "btn-add-entity");
hit = CE.hitTestScene(scene, compFrame.addEqBtn.x + 10, compFrame.addEqBtn.y + 8);
assert.equal(hit.kind, "btn-add-eq");
hit = CE.hitTestScene(scene, staffNode.addAttrBtn.x + 10, staffNode.addAttrBtn.y + 5);
assert.equal(hit.kind, "btn-add-attr");

const mgrLoop = scene.fkArrows.find((a) => a.schema === "Company" && a.fk.name === "manager");
assert.ok(mgrLoop.loop);
hit = CE.hitTestScene(scene, mgrLoop.labelBox.x + 10, mgrLoop.labelBox.y + 8);
assert.equal(hit.kind, "fk");
assert.equal(hit.name, "manager");

const deptFk = scene.fkArrows.find((a) => a.schema === "Company" && a.fk.name === "deptOf");
assert.ok(!deptFk.loop);
hit = CE.hitTestScene(scene, deptFk.labelBox.x + 10, deptFk.labelBox.y + 8);
assert.equal(hit.kind, "fk");
assert.equal(hit.name, "deptOf");

const eqBadge = scene.eqBadges.find((e) => e.schema === "Company" && e.eq.name === "bossDept");
hit = CE.hitTestScene(scene, eqBadge.box.x + 12, eqBadge.box.y + 8);
assert.equal(hit.kind, "equation");
assert.equal(hit.name, "bossDept");

const mapBadge = scene.mappingBadges.find((m) => m.mapping.name === "R");
hit = CE.hitTestScene(scene, mapBadge.box.x + 15, mapBadge.box.y + 8);
assert.equal(hit.kind, "mapping");
assert.equal(hit.mapping, "R");

const mapArrow = scene.mappingArrows.find((m) => m.mapping.name === "R" && m.srcEntity === "Person");
const midX = 0.25 * mapArrow.s.x + 0.5 * mapArrow.cp.x + 0.25 * mapArrow.e.x;
const midY = 0.25 * mapArrow.s.y + 0.5 * mapArrow.cp.y + 0.25 * mapArrow.e.y;
hit = CE.hitTestScene(scene, midX, midY);
assert.equal(hit.kind, "mapping-arrow");
assert.equal(hit.mapping, "R");

console.log("catedit: all checks passed");
