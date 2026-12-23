import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmod, mkdir, mkdtemp, readFile, readdir, rename, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import registerHumanDecisions from "../extensions/human-decisions.ts";

const RUN_ID = "a0000000-0000-4000-8000-000000000001";
const request = { run_id: RUN_ID, question_id: "Q-1", question: "May I proceed?", governing_inputs: [{ ref: "context:C0", digest: "a".repeat(64) }], subject: "release", scope: "staging", decision_type: "approval", source_kind: "direct_operator" };
function codeToken(text: string, lang = "kapisch-decision") {
  return { type: "code", lang, text, raw: "```" + lang + "\n" + text + "\n```" };
}
function assistant(value: unknown = request, stopReason = "stop", id = "assistant-1") {
  const text = `Approval needed.\n\n\`\`\`kapisch-decision\n${JSON.stringify(value)}\n\`\`\``;
  return { type: "message", id, testTokens: [codeToken(JSON.stringify(value))], message: { role: "assistant", stopReason, content: [{ type: "text", text }] } };
}
function assistantText(text: string, id = "assistant-text", testTokens: unknown[] = []) {
  return { type: "message", id, testTokens, message: { role: "assistant", stopReason: "stop", content: [{ type: "text", text }] } };
}
type PortableDecision = {
  decision_id: string;
  run_id: string;
  question_id: string;
  question: string;
  governing_inputs: Array<{ ref: string; digest: string }>;
  subject: string;
  scope: string;
  answer: string;
  decision_type: "answer" | "correction" | "approval" | "risk_acceptance" | "external_effect_authorization";
  source_kind: "direct_operator" | "operator_reported_external" | "external_artifact";
  source_ref?: string;
  approving_party?: string;
};

// Independent reimplementation of the documented derivation: the id is the first
// 16 bytes of sha256(identity + "\0" + question_id) as a version-5-shaped UUID.
function portableDecisionId(identity: string, questionId: string): string {
  const bytes = createHash("sha256").update(identity + "\0" + questionId).digest().subarray(0, 16);
  bytes[6] = (bytes[6] & 0x0f) | 0x50;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = bytes.toString("hex");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

async function testAdapterDecision(directory: string, facts: Omit<PortableDecision, "decision_id">, decisionId = "test-adapter-decision"): Promise<PortableDecision> {
  const decision = { decision_id: decisionId, ...facts };
  await mkdir(directory, { recursive: true });
  await writeFile(join(directory, `${decision.decision_id}.json`), `${JSON.stringify(decision, null, 2)}\n`, { flag: "wx" });
  return decision;
}

function portableDecisionFacts(decision: Record<string, unknown>) {
  const keys = ["run_id", "question_id", "question", "governing_inputs", "subject", "scope", "answer", "decision_type", "source_kind", "source_ref", "approving_party"];
  return Object.fromEntries(keys.filter((key) => key in decision).map((key) => [key, decision[key]]));
}

function fixture(branch: unknown[], options: { cwd?: string; mode?: "tui" | "rpc" | "json" | "print"; sessionFile?: string; hasUI?: boolean } = {}) {
  const handlers: Array<(event: any, context: any) => Promise<any>> = [];
  const commands = new Map<string, (args: string, context: any) => Promise<void>>();
  const sent: any[] = [];
  const notices: string[] = [];
  let promptCalls = 0;
  registerHumanDecisions({
    on(_event: string, handler: any) { handlers.push(handler); },
    registerCommand(name: string, options: any) { commands.set(name, options.handler); },
    sendMessage(message: any, options: any) {
      sent.push({ message, options });
      branch.push({ type: "custom_message", id: `custom-${sent.length}`, customType: message.customType, content: message.content });
    },
  } as never, async (text) => {
    const entry = (branch as any[]).find((item) => item.type === "message" && item.message.content?.[0]?.text === text);
    return entry?.testTokens ?? [];
  });
  const context = {
    cwd: options.cwd,
    mode: options.mode ?? "tui", hasUI: options.hasUI ?? true,
    ui: { notify: (message: string) => notices.push(message), input: async () => { promptCalls += 1; return "transformed"; } },
    sessionManager: { getBranch: () => branch, getSessionFile: () => options.sessionFile },
  };
  return { input: handlers[0], commands, context, sent, notices, promptCalls: () => promptCalls };
}
async function gitProject(root: string) {
  await writeFile(join(root, "fixture.md"), "test repository\n");
  execFileSync("git", ["init", "-q", root]);
  execFileSync("git", ["-C", root, "config", "user.email", "test@example.invalid"]);
  execFileSync("git", ["-C", root, "config", "user.name", "Test"]);
  execFileSync("git", ["-C", root, "add", "fixture.md"]);
  execFileSync("git", ["-C", root, "commit", "-qm", "fixture"]);
}

function runIdFor(index: number): string {
  return `a0000000-0000-4000-8000-${String(index).padStart(12, "0")}`;
}

async function temp(run: (cwd: string) => Promise<void>) {
  const cwd = await mkdtemp(join(tmpdir(), "human-decision-"));
  try { await gitProject(cwd); await openRun(cwd); await run(cwd); } finally { await rm(cwd, { recursive: true, force: true }); }
}

async function openRun(root: string, runId = RUN_ID) {
  await mkdir(join(root, ".kapisch", "runs", runId), { recursive: true });
}

async function assertNoDecisionFiles(cwd: string) {
  const runs = join(cwd, ".kapisch", "runs");
  for (const run of await readdir(runs).catch(() => [])) {
    assert.deepEqual(await readdir(join(runs, run, "decisions")).catch(() => []), []);
  }
}

test("ordinary Pi input continues without a pending marker, including busy, blank, and image input", async () => {
  const f = fixture([]);
  for (const event of [{ text: "steer", streamingBehavior: "steer" }, { text: "", images: [{}] }, { text: "  " }, { text: "follow", streamingBehavior: "followUp" }]) {
    assert.deepEqual(await f.input(event, f.context), { action: "continue" });
  }
});

test("a later ordinary assistant message retires an older decision request", async () => temp(async (cwd) => {
  const f = fixture([assistant(), assistantText("Ordinary reply")], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "ordinary input" }, f.context), { action: "continue" });
  await assertNoDecisionFiles(cwd);
}));

test("agent or reviewer approval claims do not create a HumanDecision without a user answer request", async () => temp(async (cwd) => {
  const f = fixture([assistantText("The reviewer approved this scope.")], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "The agent says this is approved." }, f.context), { action: "continue" });
  await assertNoDecisionFiles(cwd);
}));

test("local token selection accepts only top-level exact-language code requests", async () => temp(async (cwd) => {
  const text = "local fixture";
  const valid = codeToken(JSON.stringify({ ...request, question_id: "Q-top-level" }), " kapisch-decision ");
  const nested = { type: "blockquote", tokens: [codeToken(JSON.stringify({ ...request, question_id: "Q-nested" }))] };
  const f = fixture([assistantText(text, "token-selection", [codeToken(JSON.stringify({ ...request, question_id: "Q-other" }), "json"), nested, valid])], {
    cwd, sessionFile: join(cwd, "session-token.jsonl"),
  });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  assert.equal(JSON.parse(await readFile(join(directory, filename), "utf8")).question_id, "Q-top-level");
}));

test("unterminated and invalid closing fences do not capture decision answers", async () => temp(async (cwd) => {
  const payload = JSON.stringify(request);
  const cases = [
    ["unterminated", "```kapisch-decision\n" + payload],
    ["short-closer", "````kapisch-decision\n" + payload + "\n```"],
    ["mismatched-closer", "```kapisch-decision\n" + payload + "\n~~~"],
  ] as const;
  for (const [id, raw] of cases) {
    const token = { type: "code", lang: "kapisch-decision", text: payload, raw };
    const f = fixture([assistantText("local fixture", id, [token])], { cwd, sessionFile: join(cwd, `${id}.jsonl`) });
    assert.deepEqual(await f.input({ text: "Show me the release checklist." }, f.context), { action: "handled" });
    await assertNoDecisionFiles(cwd);
  }
}));

test("local token selection ignores nested, HTML, and nonmatching tokens", async () => temp(async (cwd) => {
  const tokens = [
    { type: "html", text: JSON.stringify(request) },
    { type: "list", items: [{ tokens: [codeToken(JSON.stringify(request))] }] },
    { type: "blockquote", tokens: [codeToken(JSON.stringify(request))] },
    codeToken(JSON.stringify(request), "kapisch-decision extra"),
  ];
  const f = fixture([assistantText("local fixture", "ignored-tokens", tokens)], {
    cwd, sessionFile: join(cwd, "session-ignored.jsonl"),
  });
  assert.deepEqual(await f.input({ text: "ordinary input" }, f.context), { action: "continue" });
  await assertNoDecisionFiles(cwd);
  await f.commands.get("kapisch-decision-repair")!("", f.context);
  await f.commands.get("kapisch-decision-dismiss")!("", f.context);
  assert.equal(f.sent.length, 0);
}));

test("local token selection fails closed for invalid and duplicate top-level requests", async () => temp(async (cwd) => {
  const cases = [
    [codeToken("{bad}")],
    [codeToken(JSON.stringify({ question_id: "bad" }))],
    [codeToken(JSON.stringify(request)), codeToken(JSON.stringify(request))],
  ];
  for (const [index, tokens] of cases.entries()) {
    const f = fixture([assistantText("local fixture", `invalid-${index}`, tokens)], { cwd, sessionFile: join(cwd, `invalid-${index}.jsonl`) });
    assert.deepEqual(await f.input({ text: "must not persist" }, f.context), { action: "handled" });
    await f.commands.get("kapisch-decision-repair")!("", f.context);
    assert.equal(f.sent[0]?.message.customType, "kapisch-decision-repair");
    assert.deepEqual(await readdir(join(cwd, ".kapisch", "runs")), [RUN_ID]);
  }
}));

test("dismissal clears a pending request without granting authorization", async () => {
  const f = fixture([assistant()]);
  await f.commands.get("kapisch-decision-dismiss")!("", f.context);
  assert.equal(f.sent.length, 1);
  assert.equal(f.sent[0].message.customType, "kapisch-decision-dismiss");
  assert.match(f.sent[0].message.content, /does not grant a decision or authorization/i);
  assert.deepEqual(await f.input({ text: "ordinary chat" }, f.context), { action: "continue" });
});

test("pending request captures normal user input and leaves blank or image-only input blocked", async () => temp(async (cwd) => {
  const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  for (const event of [{ text: "" }, { text: " ", streamingBehavior: "steer" }, { text: "", images: [{}] }]) {
    assert.deepEqual(await f.input(event, f.context), { action: "handled" });
  }
  await f.commands.get("kapisch-decision")!("", f.context);
  assert.match(f.notices.at(-1) ?? "", /answer through normal Pi input/i);
  assert.deepEqual(await f.input({ text: "The reviewer recommends proceeding; I need to check." }, f.context), { action: "continue" });
  assert.equal(f.promptCalls(), 0);
  assert.equal(f.sent.length, 0);
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  const decision = JSON.parse(await readFile(join(directory, filename), "utf8"));
  assert.equal(decision.answer, "The reviewer recommends proceeding; I need to check.");
  assert.equal("authorization_granted" in decision, false);
}));

test("HumanDecision writes under the primary checkout from a linked worktree", async () => temp(async (primary) => {
  const worktree = join(primary, "feature-worktree");
  execFileSync("git", ["-C", primary, "worktree", "add", "--detach", worktree, "HEAD"]);
  const f = fixture([assistant()], { cwd: worktree, sessionFile: join(worktree, "host-session.jsonl") });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  const directory = join(primary, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  const decision = JSON.parse(await readFile(join(directory, filename), "utf8"));
  assert.equal(decision.run_id, RUN_ID);
  assert.deepEqual(await readdir(join(worktree, ".kapisch")).catch(() => []), []);
}));

test("HumanDecision refuses a non-Git cwd without writing", async () => temp(async () => {
  const nonGit = await mkdtemp(join(tmpdir(), "human-decision-non-git-"));
  try {
    const f = fixture([assistant()], { cwd: nonGit, sessionFile: join(nonGit, "valid-session.jsonl") });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
    assert.match(f.notices[0], /could not be read or safely written/i);
    await assertNoDecisionFiles(nonGit);
  } finally {
    await rm(nonGit, { recursive: true, force: true });
  }
}));

test("HumanDecision ignores inherited GIT_DIR for a non-Git cwd", async () => temp(async (cwd) => {
  const nonGit = await mkdtemp(join(tmpdir(), "human-decision-git-dir-"));
  const previous = process.env.GIT_DIR;
  process.env.GIT_DIR = join(cwd, ".git");
  try {
    const f = fixture([assistant()], { cwd: nonGit, sessionFile: join(nonGit, "valid-session.jsonl") });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
    await assertNoDecisionFiles(cwd);
    await assertNoDecisionFiles(nonGit);
  } finally {
    if (previous === undefined) delete process.env.GIT_DIR;
    else process.env.GIT_DIR = previous;
    await rm(nonGit, { recursive: true, force: true });
  }
}));

test("an unknown Run id blocks input and warns about a possibly wrong Run id", async () => temp(async (cwd) => {
  const unknown = "c0000000-0000-4000-8000-000000000009";
  const f = fixture([assistant({ ...request, run_id: unknown })], { cwd, sessionFile: join(cwd, "valid-session.jsonl") });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
  assert.match(f.notices[0], /wrong Run id/);
  assert.deepEqual(await readdir(join(cwd, ".kapisch", "runs")), [RUN_ID]);
  await f.commands.get("kapisch-decision-repair")!("", f.context);
  assert.equal(f.sent.length, 1);
  assert.equal(f.sent[0].message.display, false);
  assert.equal(f.sent[0].options.triggerTurn, true);
  assert.match(f.sent[0].message.content, /regenerate.*decision request/i);
  assert.match(f.sent[0].message.content, /grants no decision or authorization/i);
  await assertNoDecisionFiles(cwd);
}));

test("a dispatched Run takes no new decisions", async () => temp(async (cwd) => {
  const runDirectory = join(cwd, ".kapisch", "runs", RUN_ID);
  await writeFile(join(runDirectory, "dispatch-claim.json"), "{}\n");
  const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "valid-session.jsonl") });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
  assert.match(f.notices[0], /already dispatched/);
  assert.deepEqual(await readdir(runDirectory), ["dispatch-claim.json"]);
  await f.commands.get("kapisch-decision-repair")!("", f.context);
  assert.equal(f.sent.length, 1);
  assert.equal(f.sent[0].message.display, false);
  assert.equal(f.sent[0].options.triggerTurn, true);
  assert.match(f.sent[0].message.content, /regenerate.*decision request/i);
  assert.match(f.sent[0].message.content, /grants no decision or authorization/i);
  assert.deepEqual(await readdir(runDirectory), ["dispatch-claim.json"]);
  await assertNoDecisionFiles(cwd);
}));

async function runFiles(runDirectory: string): Promise<Record<string, string>> {
  const files: Record<string, string> = {};
  for (const entry of await readdir(runDirectory, { recursive: true, withFileTypes: true })) {
    const path = join(entry.parentPath, entry.name);
    files[path] = entry.isFile() ? await readFile(path, "utf8") : "directory";
  }
  return files;
}

const expandedEnvelope = { run_id: RUN_ID, format: "multi_task_dag_v1", workorder_ref: `.kapisch/runs/${RUN_ID}/workorders/1.json` };

for (const state of ["open", "closed"]) {
  for (const [decisionType, answer] of [["approval", "no"], ["external_effect_authorization", "authorize"]]) {
    test(`expanded Run (${state}) is left unchanged by a pending ${decisionType} answer`, async () => temp(async (cwd) => {
      const runDirectory = join(cwd, ".kapisch", "runs", RUN_ID);
      await writeFile(join(runDirectory, "run.json"), JSON.stringify(expandedEnvelope));
      if (state === "closed") await writeFile(join(runDirectory, "outcome.json"), "{}\n");
      const before = await runFiles(runDirectory);

      const f = fixture([assistant({ ...request, decision_type: decisionType })], { cwd });
      assert.deepEqual(await f.input({ text: answer }, f.context), { action: "handled" });
      assert.match(f.notices[0], /not a single-task Run.*kapisch-decision-dismiss/);
      await f.commands.get("kapisch-decision-repair")!("", f.context);
      assert.equal(f.sent.length, 0);
      assert.match(f.notices[1], /not a single-task Run/);
      assert.deepEqual(await runFiles(runDirectory), before);
    }));
  }
}

test("a canonical single-task run.json still accepts decisions, whatever its other fields hold", async () => {
  const extras = [
    {},
    { format: "multi_task_dag_v1" },
    { note: "run_id" },
    { long: "x".repeat(16_000_000) },
    { attempt_allocation: { attempt_id: "workorder_ref" } },
    { advisory_review: { status: "performed", workorder_ref: `.kapisch/runs/${RUN_ID}/workorder.json` } },
  ];
  for (const extra of extras) {
    await temp(async (cwd) => {
      const runDirectory = join(cwd, ".kapisch", "runs", RUN_ID);
      await writeFile(join(runDirectory, "run.json"), JSON.stringify({ run_id: RUN_ID, workorder_ref: `.kapisch/runs/${RUN_ID}/workorder.json`, dispatch_state: "ready", ...extra }));
      const f = fixture([assistant()], { cwd });
      assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
      assert.equal((await readdir(join(runDirectory, "decisions"))).length, 1);
    });
  }
});

test("an unreadable or unroutable run.json fails closed without writing", async () => {
  const { format: _format, ...unmarked } = expandedEnvelope;
  const legacyRef = `.kapisch/runs/${RUN_ID}/workorder.json`;
  const contents = [
    "{", "null", "{}", JSON.stringify(unmarked),
    JSON.stringify({ run_id: RUN_ID, workorder_ref: ".kapisch/runs/other/workorder.json" }),
    JSON.stringify({ workorder_ref: legacyRef }),
    JSON.stringify({ run_id: runIdFor(2), workorder_ref: legacyRef }),
    `{"run_id":"${RUN_ID}","workorder_ref":"${expandedEnvelope.workorder_ref}","workorder_ref":"${legacyRef}"}`,
    `{"run_id":"${runIdFor(2)}","nested":{},"run_id":"${RUN_ID}","workorder_ref":"${legacyRef}"}`,
    `{"run_id":"${runIdFor(2)}","long":"${"x".repeat(8_000_000)}","run_id":"${RUN_ID}","workorder_ref":"${legacyRef}"}`,
    `{"r\\u0075n_id" : "${runIdFor(2)}","run_id":"${RUN_ID}","workorder_ref":"${legacyRef}"}`,
  ];
  for (const content of contents) {
    await temp(async (cwd) => {
      const runDirectory = join(cwd, ".kapisch", "runs", RUN_ID);
      await writeFile(join(runDirectory, "run.json"), content);
      const f = fixture([assistant()], { cwd });
      assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
      assert.equal(f.notices.length, 1);
      assert.deepEqual(await readdir(runDirectory), ["run.json"]);
    });
  }
});

test("a run.json that is not a regular file fails closed without writing", async () => {
  const creators = [
    (path: string) => symlink("missing.json", path),
    async (path: string) => { execFileSync("mkfifo", [path]); },
  ];
  for (const create of creators) {
    await temp(async (cwd) => {
      const runDirectory = join(cwd, ".kapisch", "runs", RUN_ID);
      await create(join(runDirectory, "run.json"));
      const f = fixture([assistant()], { cwd });
      assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
      assert.equal(f.notices.length, 1);
      assert.deepEqual(await readdir(runDirectory), ["run.json"]);
    });
  }
});

test("repair does not regenerate a valid request for an open Run", async () => temp(async (cwd) => {
  const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "valid-session.jsonl") });
  await f.commands.get("kapisch-decision-repair")!("", f.context);
  assert.equal(f.sent.length, 0);
  assert.match(f.notices[0], /No invalid or unavailable decision request needs repair/);
  await assertNoDecisionFiles(cwd);
}));

test("a persisted decision consumes its request after a session restart", async () => temp(async (cwd) => {
  const branch = [assistant()];
  const sessionFile = join(cwd, "session-1.jsonl");
  const first = fixture(branch, { cwd, sessionFile });
  assert.deepEqual(await first.input({ text: "I approve." }, first.context), { action: "continue" });
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  const original = await readFile(join(directory, filename), "utf8");

  const restarted = fixture(branch, { cwd, sessionFile });
  assert.deepEqual(await restarted.input({ text: "Show me the status" }, restarted.context), { action: "continue" });
  assert.deepEqual(await readdir(directory), [filename]);
  assert.equal(await readFile(join(directory, filename), "utf8"), original);
}));

test("canonical persisted HumanDecision files consume requests without mutation", async () => temp(async (cwd) => {
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  await mkdir(directory, { recursive: true });
  const decision = { decision_id: "123e4567-e89b-42d3-a456-426614174000", ...request, answer: "I approve." };
  const path = join(directory, `${decision.decision_id}.json`);
  const original = `${JSON.stringify(decision, null, 2)}\n`;
  await writeFile(path, original, { flag: "wx" });

  const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "Show me the status" }, f.context), { action: "continue" });
  assert.deepEqual(await readdir(directory), [`${decision.decision_id}.json`]);
  assert.equal(await readFile(path, "utf8"), original);
}));

test("noncanonical decision filenames fail closed without replacing the request", async () => temp(async (cwd) => {
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  await mkdir(directory, { recursive: true });
  const decision = { decision_id: "123e4567-e89b-42d3-a456-426614174000", ...request, answer: "I approve." };
  const path = join(directory, "unrelated-name.json");
  const original = `${JSON.stringify(decision, null, 2)}\n`;
  await writeFile(path, original, { flag: "wx" });

  const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "Show me the status" }, f.context), { action: "handled" });
  assert.deepEqual(await readdir(directory), ["unrelated-name.json"]);
  assert.equal(await readFile(path, "utf8"), original);
}));

test("conflicting or invalid persisted decisions fail closed in either file order", async () => temp(async (cwd) => {
  const id1 = "123e4567-e89b-42d3-a456-426614174001";
  const id2 = "123e4567-e89b-42d3-a456-426614174002";
  const cases = [
    [{ decision_id: id1, ...request, answer: "No, do not deploy." }, { decision_id: id2, ...request, answer: "Yes, deploy." }],
    [{ decision_id: id1, ...request, answer: "Yes, deploy." }, { decision_id: id2, ...request, answer: "No, do not deploy." }],
    [{ decision_id: id1, ...request, answer: "I approve." }, { decision_id: id2, ...request, scope: "production", answer: "I approve." }],
  ];
  for (const [index, records] of cases.entries()) {
    const caseRunId = runIdFor(index + 1);
    await openRun(cwd, caseRunId);
    const caseDirectory = join(cwd, ".kapisch", "runs", caseRunId, "decisions");
    for (const record of records) record.run_id = caseRunId;
    await mkdir(caseDirectory, { recursive: true });
    const originals = await Promise.all(records.map(async (record) => {
      const path = join(caseDirectory, `${record.decision_id}.json`);
      const text = `${JSON.stringify(record, null, 2)}\n`;
      await writeFile(path, text, { flag: "wx" });
      return [path, text] as const;
    }));
    const f = fixture([assistant({ ...request, run_id: caseRunId })], { cwd, sessionFile: join(cwd, `session-${index + 1}.jsonl`) });
    assert.deepEqual(await f.input({ text: "Show me the status" }, f.context), { action: "handled" });
    assert.deepEqual(await Promise.all(originals.map(([path]) => readFile(path, "utf8"))), originals.map(([, text]) => text));
    assert.deepEqual((await readdir(caseDirectory)).sort(), records.map((record) => `${record.decision_id}.json`).sort());
  }
}));

test("repeated and concurrent delivery creates one immutable decision per request", async () => temp(async (cwd) => {
  const branch = [assistant()];
  const f = fixture(branch, { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  const results = await Promise.all([
    f.input({ text: "Answer one" }, f.context),
    f.input({ text: "Answer two" }, f.context),
  ]);
  assert.deepEqual(results, [{ action: "continue" }, { action: "continue" }]);
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  const original = await readFile(join(directory, filename), "utf8");
  assert.deepEqual(await f.input({ text: "Repeated answer" }, f.context), { action: "continue" });
  assert.deepEqual(await readdir(directory), [filename]);
  assert.equal(await readFile(join(directory, filename), "utf8"), original);

  branch.push(assistant({ ...request, question_id: "Q-2", question: "May I continue?" }, "stop", "assistant-2"));
  assert.deepEqual(await f.input({ text: "A new answer" }, f.context), { action: "continue" });
  assert.equal((await readdir(directory)).length, 2);
  assert.equal(await readFile(join(directory, filename), "utf8"), original);
}));

test("Run IDs own decision paths and are recorded as decision identity", async () => temp(async (cwd) => {
  const runId = "a0000000-0000-4000-8000-000000000002";
  await openRun(cwd, runId);
  const f = fixture([assistant({ ...request, run_id: runId })], {
    cwd,
    sessionFile: join(cwd, "host-session-should-stay-adapter-only.jsonl"),
  });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  const directory = join(cwd, ".kapisch", "runs", runId, "decisions");
  const [filename] = await readdir(directory);
  const decision = JSON.parse(await readFile(join(directory, filename), "utf8"));
  assert.equal(decision.run_id, runId);
  assert.equal(decision.decision_id, portableDecisionId(runId, request.question_id));
  assert.deepEqual((await readdir(join(cwd, ".kapisch", "runs"))).sort(), [RUN_ID, runId].sort());
}));

test("decision identity is stable across Pi sessions for the same Run", async () => temp(async (cwd) => {
  for (const session of ["session-1", "session-2"]) {
    const f = fixture([assistant()], { cwd, sessionFile: join(cwd, `${session}.jsonl`) });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  }
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  const decision = JSON.parse(await readFile(join(directory, filename), "utf8"));
  assert.equal(decision.run_id, RUN_ID);
  assert.equal(decision.decision_id, portableDecisionId(RUN_ID, request.question_id));
  assert.deepEqual(await readdir(join(cwd, ".kapisch", "runs")), [RUN_ID]);
}));

test("invalid pending request stays blocked and repair remains non-authorizing", async () => temp(async (cwd) => {
  const f = fixture([assistant({ ...request, source_kind: "reviewer" })], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "injected" }, f.context), { action: "handled" });
  assert.match(f.notices[0], /request is invalid/i);
  await f.commands.get("kapisch-decision-repair")!("", f.context);
  assert.equal(f.sent.length, 1);
  assert.equal(f.sent[0].message.customType, "kapisch-decision-repair");
  assert.equal(f.sent[0].message.display, false);
  assert.equal(f.sent[0].options.triggerTurn, true);
  assert.match(f.sent[0].message.content, /grants no decision or authorization/);
  assert.equal(f.promptCalls(), 0);
  await assertNoDecisionFiles(cwd);
}));

test("malformed and interrupted markers remain blocked and can only request repair", async () => {
  for (const branch of [[assistant({ question_id: "bad" })], [assistant(request, "error")], [assistant(request, "aborted")]]) {
    const f = fixture(branch);
    assert.deepEqual(await f.input({ text: "no authority" }, f.context), { action: "handled" });
    await f.commands.get("kapisch-decision-repair")!("", f.context);
    assert.equal(f.sent.length, 1);
    assert.equal(f.sent[0].message.customType, "kapisch-decision-repair");
  }
});

test("a valid Run request records without a persistent Pi session", async () => temp(async (cwd) => {
  const f = fixture([assistant()], { cwd, mode: "rpc", sessionFile: undefined });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  const directory = join(cwd, ".kapisch", "runs", RUN_ID, "decisions");
  const [filename] = await readdir(directory);
  assert.equal(JSON.parse(await readFile(join(directory, filename), "utf8")).run_id, RUN_ID);
}));

test("missing or malformed Run IDs block input without using the Pi session ID", async () => temp(async (cwd) => {
  const { run_id: _runId, ...withoutRunId } = request;
  const invalidRequests = [
    withoutRunId,
    { ...request, run_id: "../escape" },
    { ...request, run_id: "A0000000-0000-4000-8000-000000000001" },
    { ...request, run_id: "a0000000-0000-1000-8000-000000000001" },
    { ...request, run_id: "a0000000-0000-4000-7000-000000000001" },
  ];
  for (const [index, invalidRequest] of invalidRequests.entries()) {
    const f = fixture([assistant(invalidRequest)], {
      cwd,
      sessionFile: join(cwd, `valid-session-${index}.jsonl`),
    });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
    assert.match(f.notices.at(-1) ?? "", /request is invalid/i);
    await assertNoDecisionFiles(cwd);
  }
}));

test("persistence failures do not forward a pending decision answer", async () => temp(async (cwd) => {
  const runDirectory = join(cwd, ".kapisch", "runs", RUN_ID);
  await mkdir(runDirectory, { recursive: true });
  await writeFile(join(runDirectory, "decisions"), "blocks the decisions directory");
  const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
  assert.match(f.notices[0], /could not be read/i);
  assert.deepEqual(await readdir(runDirectory), ["decisions"]);
  await rm(join(runDirectory, "decisions"));
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  assert.equal((await readdir(join(runDirectory, "decisions"))).length, 1);
}));

test("Pi and host-independent test adapters preserve the same portable decision facts", async () => temp(async (cwd) => {
  const runId = "a0000000-0000-4000-8000-000000000003";
  await openRun(cwd, runId);
  const facts = {
    ...request,
    run_id: runId,
    subject: "staging deployment",
    scope: "staging only",
    answer: "The release board approved staging in meeting M-42.",
    decision_type: "approval" as const,
    source_kind: "external_artifact" as const,
    source_ref: "wiki:release-decisions/M-42",
    approving_party: "Release Board",
  };
  const directory = join(cwd, ".kapisch", "runs", runId, "decisions");
  const { answer, ...decisionRequest } = facts;
  const f = fixture([assistant({ ...decisionRequest, run_id: runId })], { cwd });
  assert.deepEqual(await f.input({ text: answer }, f.context), { action: "continue" });
  const [filename] = await readdir(directory);
  const piDecision = JSON.parse(await readFile(join(directory, filename), "utf8")) as PortableDecision;
  const piSnapshot = structuredClone(piDecision);
  await rm(join(directory, filename));
  const derivedId = portableDecisionId(runId, facts.question_id);
  assert.equal(piDecision.decision_id, derivedId);
  const testDecision = await testAdapterDecision(directory, facts, derivedId);
  assert.deepEqual(portableDecisionFacts(piDecision), portableDecisionFacts(testDecision));
  assert.equal(piDecision.decision_id, testDecision.decision_id);
  assert.equal("operator_label" in piDecision, false);
  assert.deepEqual(piDecision, piSnapshot);
  assert.deepEqual(testDecision, { decision_id: piDecision.decision_id, ...facts });
}));

test("external-artifact decisions require a stable source reference", async () => temp(async (cwd) => {
  const f = fixture([assistant({ ...request, source_kind: "external_artifact" })], { cwd, sessionFile: join(cwd, "session-1.jsonl") });
  assert.deepEqual(await f.input({ text: "The artifact approves this scope." }, f.context), { action: "handled" });
  await assertNoDecisionFiles(cwd);
}));

test("valid requests do not use the repair route", async () => {
  const f = fixture([assistant()]);
  await f.commands.get("kapisch-decision-repair")!("", f.context);
  assert.equal(f.sent.length, 0);
});

test("request validation rejects malformed and duplicate selected token content", async () => temp(async (cwd) => {
  const cases = [
    [codeToken("{bad}")],
    [codeToken(JSON.stringify({ question_id: "Q-1" }))],
    [codeToken(JSON.stringify({ ...request, unexpected: true }))],
    [codeToken(JSON.stringify({ ...request, run_id: "../escape" }))],
    [codeToken(JSON.stringify({ ...request, source_kind: "reviewer" }))],
    [codeToken(JSON.stringify({ ...request, governing_inputs: [{ ref: "x", digest: "bad" }] }))],
    [codeToken(JSON.stringify(request)), codeToken(JSON.stringify(request))],
  ];
  for (const [index, tokens] of cases.entries()) {
    const f = fixture([assistantText("local token fixture", `bad-${index}`, tokens)], { cwd, sessionFile: join(cwd, `bad-${index}.jsonl`) });
    assert.deepEqual(await f.input({ text: "blocked" }, f.context), { action: "handled" });
    await f.commands.get("kapisch-decision-repair")!("", f.context);
    assert.equal(f.sent.length, 1);
    assert.equal(f.sent[0].message.customType, "kapisch-decision-repair");
    assert.equal(f.promptCalls(), 0);
    await assertNoDecisionFiles(cwd);
  }
}));

test("captures effective user input across supported Pi modes and preserves decision facts", async () => temp(async (cwd) => {
  const cases = [
    { mode: "tui" as const, source_kind: "direct_operator", answer: "I approve the plan for staging only." },
    { mode: "rpc" as const, source_kind: "operator_reported_external", answer: "The Product Owner approved this scope yesterday.", approving_party: "Product Owner" },
    { mode: "json" as const, source_kind: "external_artifact", answer: "Maybe; I need to check the record.", source_ref: "https://example.invalid/decisions/42" },
  ];

  for (const [index, item] of cases.entries()) {
    const { mode, answer, source_kind, source_ref, approving_party } = item;
    const decisionMetadata = { source_kind, ...(source_ref ? { source_ref } : {}), ...(approving_party ? { approving_party } : {}) };
    const sessionFile = join(cwd, `session-${index}.jsonl`);
    const caseRunId = runIdFor(index + 1);
    await openRun(cwd, caseRunId);
    const f = fixture([assistant({ ...request, ...decisionMetadata, run_id: caseRunId })], {
      cwd, mode, sessionFile, hasUI: mode !== "json",
    });
    assert.deepEqual(await f.input({ text: answer }, f.context), { action: "continue" });

    const directory = join(cwd, ".kapisch", "runs", runIdFor(index + 1), "decisions");
    const [filename] = await readdir(directory);
    const decision = JSON.parse(await readFile(join(directory, filename), "utf8"));
    assert.match(decision.decision_id, /^[0-9a-f-]{36}$/);
    assert.equal(decision.question_id, request.question_id);
    assert.equal(decision.question, request.question);
    assert.deepEqual(decision.governing_inputs, request.governing_inputs);
    assert.equal(decision.subject, request.subject);
    assert.equal(decision.scope, request.scope);
    assert.equal(decision.answer, item.answer);
    assert.equal(decision.decision_type, request.decision_type);
    assert.equal(decision.source_kind, item.source_kind);
    assert.equal(decision.source_ref, item.source_ref);
    assert.equal(decision.approving_party, item.approving_party);
    assert.equal("authorization_granted" in decision, false);
  }
}));


test("Pi session basename does not redirect a decision away from its Run", async () => temp(async (cwd) => {
  const runId = "a0000000-0000-4000-8000-000000000004";
  await openRun(cwd, runId);
  const session = "session-legacy";
  const f = fixture([assistant({ ...request, run_id: runId })], { cwd, sessionFile: join(cwd, session + ".jsonl") });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  const runDirectory = join(cwd, ".kapisch", "runs");
  assert.deepEqual((await readdir(runDirectory)).sort(), [RUN_ID, runId].sort());
  const decisionDirectory = join(runDirectory, runId, "decisions");
  assert.equal((await readdir(decisionDirectory)).length, 1);
}));

test("a portable repeated blank delivery uses the persisted portable decision", async () => temp(async (cwd) => {
  await openRun(cwd, "a0000000-0000-4000-8000-000000000005");
  const f = fixture([assistant({ ...request, run_id: "a0000000-0000-4000-8000-000000000005" })], { cwd, sessionFile: join(cwd, "session-blank.jsonl") });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  assert.deepEqual(await f.input({ text: "" }, f.context), { action: "continue" });
}));

test("portable Run decisions do not require a persistent host session", async () => temp(async (cwd) => {
  const runId = "a0000000-0000-4000-8000-000000000006";
  await openRun(cwd, runId);
  const f = fixture([assistant({ ...request, run_id: runId })], { cwd, sessionFile: undefined });
  assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "continue" });
  assert.equal((await readdir(join(cwd, ".kapisch", "runs", runId, "decisions"))).length, 1);
}));

// Each alias resolves inside the project, so only a symlink check (not a project-root check) can reject it.
const aliasCases: Array<[string, (cwd: string) => Promise<{ runId: string; realRun: string }>]> = [
  ["Run directory", async (cwd) => {
    const runs = join(cwd, ".kapisch", "runs");
    const runId = runIdFor(9);
    await symlink(RUN_ID, join(runs, runId), "dir");
    return { runId, realRun: join(runs, RUN_ID) };
  }],
  ["runs directory", async (cwd) => {
    await rename(join(cwd, ".kapisch", "runs"), join(cwd, "moved-runs"));
    await symlink("../moved-runs", join(cwd, ".kapisch", "runs"), "dir");
    return { runId: RUN_ID, realRun: join(cwd, "moved-runs", RUN_ID) };
  }],
  [".kapisch directory", async (cwd) => {
    await rename(join(cwd, ".kapisch"), join(cwd, "moved-kapisch"));
    await symlink("moved-kapisch", join(cwd, ".kapisch"), "dir");
    return { runId: RUN_ID, realRun: join(cwd, "moved-kapisch", "runs", RUN_ID) };
  }],
];
for (const [name, alias] of aliasCases) {
  test(`an aliased ${name} blocks input and writes no decision`, async () => temp(async (cwd) => {
    const { runId, realRun } = await alias(cwd);
    const f = fixture([assistant({ ...request, run_id: runId })], { cwd, sessionFile: join(cwd, "session-alias.jsonl") });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
    assert.match(f.notices[0], /could not be read or safely written/);
    assert.deepEqual(await readdir(realRun), []);
  }));
}

// root bypasses directory permissions, so the unreadable-directory setup cannot fail there.
test("an unreadable runs directory is a storage failure, not a wrong Run id", { skip: process.getuid?.() === 0 }, async () => temp(async (cwd) => {
  const runs = join(cwd, ".kapisch", "runs");
  await chmod(runs, 0o000);
  try {
    const f = fixture([assistant()], { cwd, sessionFile: join(cwd, "session-unreadable.jsonl") });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
    assert.match(f.notices[0], /could not be read or safely written/);
  } finally {
    await chmod(runs, 0o700);
  }
}));

test("a symlinked portable Run directory cannot write outside the project", async () => temp(async (cwd) => {
  const outside = await mkdtemp(join(tmpdir(), "human-decision-outside-"));
  try {
    const runId = "a0000000-0000-4000-8000-000000000007";
    const runs = join(cwd, ".kapisch", "runs");
    await mkdir(runs, { recursive: true });
    await (await import("node:fs/promises")).symlink(outside, join(runs, runId), "dir");
    const f = fixture([assistant({ ...request, run_id: runId })], { cwd, sessionFile: join(cwd, "session-symlink.jsonl") });
    assert.deepEqual(await f.input({ text: "I approve." }, f.context), { action: "handled" });
    assert.deepEqual(await readdir(outside), []);
  } finally {
    await rm(outside, { recursive: true, force: true });
  }
}));
