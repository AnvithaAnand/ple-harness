// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

/**
 * Routes pi's read, write, edit, and bash tools to the task container through
 * the taskbridge Relay (TASK_RELAY_URL). The tools resolve relative paths and
 * run commands in the task's working directory (TASK_WORKDIR).
 */
import {
  type ExtensionAPI,
  createBashToolDefinition,
  createEditToolDefinition,
  createReadToolDefinition,
  createWriteToolDefinition,
} from '@earendil-works/pi-coding-agent';
import {readFile} from 'node:fs/promises';
import {writeFileSync} from 'node:fs';
import http from 'node:http';
import {guard} from './context-budget.cjs';
import {tmpdir} from 'node:os';
import path from 'node:path';

const RELAY = process.env.TASK_RELAY_URL ?? "";
const WORKDIR = process.env.TASK_WORKDIR ?? "/";
const MAX_EXEC_SEC = 600;
const IMAGES: Record<string, string> = {
	".png": "image/png",
	".jpg": "image/jpeg",
	".jpeg": "image/jpeg",
	".gif": "image/gif",
	".webp": "image/webp",
};

interface RelayResponse {
	ok?: boolean;
	error?: string;
	truncated?: boolean;
	size?: number;
	content_b64?: string;
	output?: string;
	timed_out?: boolean;
	exit_code: number;
}

function relay(route: string, body: object): Promise<RelayResponse> {
	const url = new URL(`${RELAY}/${route}`);
	const data = Buffer.from(JSON.stringify(body));
	return new Promise((resolve, reject) => {
		const req = http.request(
			{
				hostname: url.hostname,
				port: url.port,
				path: url.pathname,
				method: "POST",
				headers: { "Content-Type": "application/json", "Content-Length": data.length },
			},
			(res) => {
				const chunks: Buffer[] = [];
				res.on("data", (chunk) => chunks.push(chunk));
				res.on("end", () => {
					try {
						const out = JSON.parse(Buffer.concat(chunks).toString() || "{}") as RelayResponse;
						if (res.statusCode !== 200) reject(new Error(out.error ?? `relay answered ${res.statusCode}`));
						else if (out.ok === false) reject(new Error(out.error));
						else resolve(out);
					} catch (err) {
						reject(err);
					}
				});
			},
		);
		req.on("error", reject);
		req.end(data);
	});
}

function quote(s: string): string {
	return `'${s.replace(/'/g, `'\\''`)}'`;
}

/**
 * Wraps `tool` so relative paths (e.g., "../data.csv") resolve and commands
 * start in `workdir`.
 *
 * `pi` uses the cwd of the context passed to a tool (which defaults to pi's own
 * scratch directory), so the tool receives a derived context whose `cwd` is
 * `workdir`. `Object.create` preserves the context's other properties, which pi
 * reads lazily.
 */
// tslint:disable-next-line:no-any
export function inTask(tool: any, workdir: string): any {
	return {
		...tool,
		// tslint:disable-next-line:no-any
		execute: (id: string, params: unknown, signal: unknown, onUpdate: unknown, ctx: any) =>
			tool.execute(id, params, signal, onUpdate, ctx && Object.create(ctx, { cwd: { value: workdir } })),
	};
}

/**
 * Returns a bash call's time limit in seconds: pi's `timeout` when it is a
 * positive number (or numeric string), capped at `max`. Zero, a negative
 * number, or an omitted value returns `max`, since 0 represents "no limit" in
 * pi.
 */
export function execLimit(timeout: unknown, max: number): number {
	const seconds = typeof timeout === "string" && timeout.trim() !== "" ? Number(timeout) : timeout;
	const usable = typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0;
	return usable ? Math.max(1, Math.ceil(Math.min(seconds, max))) : max;
}

/**
 * Formats `exec` output as shown by a bash call, appending a truncation notice
 * at the end when the evaluator cut the middle of the output.
 */
export function execOutput(output: string, truncated: boolean): string {
	const note = "\n[the output was over 100 KB, so its middle was cut; write it to a file and read that in parts]\n";
	return truncated ? output + note : output;
}

/**
 * Returns true if `p` is pi's own temporary log file holding a long command's
 * output (`<tmp>/pi-bash-<16 hex>.log`), which stays local to the harness.
 */
export function isLocalTemp(p: string, tmp: string): boolean {
	return path.dirname(p) === tmp && /^pi-[a-z]+-[0-9a-f]{16}\.log$/.test(path.basename(p));
}

/**
 * Registers taskbridge-backed read, write, edit, and bash tools on the pi
 * coding agent extension API.
 */
// tslint:disable-next-line:no-default-export
export default function registerTaskTools(pi: ExtensionAPI) {
	// pi saves a long command's output to a local temp file and points the model at it; reads of that file stay local.
	// Keep recovery in the same Pi session, with the original assignment,
	// tool/result pairs and the outgoing token guard. Never parse a failed
	// generation into an action. The new model turn must make its own call.
	let pendingCorrection = "";
	let writeFields = "";
	let corrected = false;
	let declared: string[] = [];
	pi.on("before_provider_request", (event, ctx) => {
		const body = event.payload as any;
		if (body?.model !== "gpt-oss-120b") return;
		declared = (body.tools ?? []).map((tool: any) => tool.function?.name)
			.filter((name: unknown) => typeof name === "string");
		const params = body.tools?.find((t: any) => t.function?.name === "write")?.function?.parameters;
		const fields = ["path", "content"];
		writeFields = fields.every(k => params?.required?.includes(k) && params?.properties?.[k]?.type === "string")
			? fields.map(k => k + ": " + params.properties[k].type).join(", ") : "";
		const system = body.messages?.find((m: any) => m.role === "system");
		if (declared.length && typeof system?.content === "string") {
			const rule = "Use only these exact tool names: " + declared.join(", ") +
				". Use the bare name in each function call, without any prefix or namespace.";
			const payload = {...body, messages: body.messages.map((m: any) =>
				m === system ? {...m, content: m.content + "\n" + rule} : m)};
			return guard(payload, ctx);
		}
		return guard(body, ctx);
	});
	pi.on("turn_end", event => {
		const msg = event.message as any;
		pendingCorrection = "";
		if (corrected || !declared.length || event.outcome !== "error" || event.toolResults.length ||
			msg?.stopReason !== "error" || msg.content?.some((p: any) => p.type === "toolCall")) return;
		const error = msg.errorMessage ?? "";
		if (/tool call validation failed:.*not in request\.tools/i.test(error)) {
			pendingCorrection = "Tool name rejected before dispatch. No action ran on that turn. " +
				"Choose a fresh call using exactly one bare name from: " + declared.join(", ") + ".";
		} else if (writeFields &&
			/tool call validation failed:\s*parameters for tool write did not match schema:\s*errors:\s*\[missing properties:\s*'path',\s*'content'\]\s*$/i.test(error)) {
			pendingCorrection = "Write rejected before dispatch. No action ran on that turn. " +
				"Make one fresh write call. Required top-level arguments: " + writeFields +
				". Supply the intended filename as path and the complete file text as content. " +
				"For a JSON file, serialize the object as the content string. Do not pass its fields as tool arguments.";
		}
	});
	pi.on("agent_before_settle", event => {
		if (event.outcome !== "error" || !pendingCorrection || corrected) return;
		// The draft and repair processes share this private task directory.
		// Never create another retry after the first process used it.
		const dir = process.env.PI_CODING_AGENT_DIR;
		if (!dir) return;
		try {
			writeFileSync(path.join(dir, ".name-recovery"), "used", {flag:"wx", mode:0o600});
		} catch { return; }
		const instruction = pendingCorrection;
		pendingCorrection = "";
		corrected = true;
		return {
			entries: [{type: "custom_message" as const, customType: "tool-validation-correction",
				display: false, content: instruction + " Do not repeat completed actions."}],
			continue: true
		};
	});
	const isLocal = (p: string) => isLocalTemp(p, tmpdir());

	const readOp = async (p: string) => {
		if (isLocal(p)) return readFile(p);
		const r = await relay("read_file", { path: p });
		if (r.truncated) throw new Error(`${p} is ${r.size} bytes, over the 10 MB a read returns; use bash on it`);
		return Buffer.from(r.content_b64 ?? "", "base64");
	};
	const writeOp = async (p: string, content: string) => {
		await relay("write_file", { path: p, content_b64: Buffer.from(content).toString("base64") });
	};
	// No separate access check: readOp and writeOp report a missing or unwritable file, one round trip fewer.
	const access = async () => {};
	// tslint:disable-next-line:no-any
	const repairScript = process.env.PLE_REPAIR_SCRIPT;
	const runner = process.env.PLE_REPAIR_RUNNER;
	const maxActions = Number(process.env.PLE_REPAIR_LIMIT || 0);
	let started = 0;
	const register = (tool: any) => {
		const routed = inTask(tool, WORKDIR);
		const output = process.env.PLE_IFC_TARGET;
        const copy = process.env.PLE_IFC_COPY;
        const script = output ? "build_model.py" : process.env.PLE_ARCHIVE_BUILD ? "build_submission.py" : "";
        if (!maxActions && !script && !process.env.PLE_CALCULATION) return pi.registerTool(routed);
		pi.registerTool({
			...routed,
			execute: async (id: string, params: any, signal: any, update: any, ctx: any) => {
				if (maxActions && ++started > maxActions) {
					ctx.abort();
					throw new Error("Repair action limit reached. Retaining checkpoint.");
				}
				// In repair mode bind the script to the resolved assignment directory.
				// Never trust a model-transcribed absolute project name for this file.
				if (repairScript && ["write","edit"].includes(tool.name) &&
					typeof params.path === "string" && path.basename(params.path) === "repair.py" &&
					(params.path === "repair.py" || path.basename(path.dirname(params.path)) === ".repair-state")) {
					params = {...params, path: repairScript};
				}
				const changesFile = ["write","edit"].includes(tool.name) && typeof params.path === "string";
                if (changesFile && output && copy && path.resolve(WORKDIR,params.path) === path.resolve(WORKDIR,output))
                    params = {...params, path: copy};
                const result = await routed.execute(id, params, signal, update, ctx);
                if (changesFile && process.env.PLE_CALCULATION && !result.isError &&
                    path.resolve(WORKDIR,params.path) === path.resolve(WORKDIR,"calculation.json")) {
                    const calc = await relay("exec", {command:"cd "+quote(WORKDIR)+
                        " && python3 -I .ple-work/apply.py", timeout_sec:60});
                    return {...result,isError:calc.exit_code!==0,
                        content:[{type:"text",text:(calc.output || "").slice(-1100)}]};
                }
                if (changesFile && script && !result.isError &&
                    path.resolve(WORKDIR,params.path) === path.resolve(WORKDIR,script)) {
                    const ran = await relay("exec", {command: "cd " + quote(WORKDIR) +
                        " && python3 -I " + quote(script), timeout_sec: 75});
                    const text = "Script exit " + ran.exit_code + ". " +
                        (ran.output || "").slice(-1500) + " Check saved output, edit the script if needed.";
                    return {...result,isError:ran.exit_code!==0,content:[...result.content,{type:"text",text}]};
                }
				if (!repairScript || !runner || !["write","edit"].includes(tool.name) ||
					path.resolve(WORKDIR, params.path || "") !== repairScript) return result;
				const r = await relay("exec", {
					command: "cd " + quote(WORKDIR) + " && python3 -I " + quote(runner), timeout_sec: 75,
				});
				const message = (r.exit_code === 0 ? "Saved repair result: " :
					"Repair failed. Edit the saved script. Last checkpoint retained. ") +
					(r.output || "").slice(-1700);
				return { ...result, isError: r.exit_code !== 0,
					content: [...result.content, {type:"text", text:message}] };
			},
		});
	};

	register(
		createReadToolDefinition(WORKDIR, {
			operations: {
				readFile: readOp,
				access,
				detectImageMimeType: async (p) => IMAGES[path.extname(p).toLowerCase()] ?? null,
			},
		}),
	);
	// The relay's write_file creates missing parent directories.
	register(createWriteToolDefinition(WORKDIR, { operations: { writeFile: writeOp, mkdir: async () => {} } }));
	register(createEditToolDefinition(WORKDIR, { operations: { readFile: readOp, writeFile: writeOp, access } }));
	register(
		createBashToolDefinition(WORKDIR, {
			operations: {
				exec: async (command, cwd, { onData, signal, timeout }) => {
					if (signal?.aborted) throw new Error("aborted");
					const limit = execLimit(timeout, MAX_EXEC_SEC);
					const run = relay("exec", { command: `cd ${quote(cwd)} || exit 1\n${command}`, timeout_sec: limit });
					// The relay cannot cancel an exec: an abort stops the wait, and the command runs on to its time limit.
					const abort = new Promise<never>((_, reject) =>
						signal?.addEventListener("abort", () => reject(new Error("aborted")), { once: true }),
					);
					const r = await Promise.race([run, abort]);
					const output = execOutput(r.output ?? "", Boolean(r.truncated));
					if (output) onData(Buffer.from(output));
					if (r.timed_out) throw new Error(`timeout:${limit}`);
					return { exitCode: r.exit_code };
				},
			},
		}),
	);

	// Give occasional workflow reminders without changing tool permissions.
	const start = Date.now();
	const budget = Number(process.env.TASK_BUDGET_SEC || 0);
	let count = 0;
	let reserved = false;
	pi.on("tool_result", (event) => {
		count++;
		const remaining = budget - (Date.now() - start) / 1000;
		let note = "";
		if (maxActions && process.env.PLE_IFC_REPAIR) {
            if (count === 4 || count === 9 || count >= maxActions - 3)
                note = "Save the corrected IFC on disk now and check its contents. Actions left: " + (maxActions-count);
        } else if (maxActions) {
			if (count === 2 || count === 6 || count >= maxActions - 3)
				note = "Checkpoint a verified edit now using write on " + (repairScript || "the working archive") +
					". Remaining actions " + Math.max(0,maxActions-count) + ", seconds " + Math.floor(remaining);
		} else if (!reserved && budget > 0 && remaining <= budget * 0.2) {
			reserved = true;
			note = "Use the remaining time to package, reopen and verify the required outputs now.";
		} else if (count === 6 || count === 12) {
			note = "Save a required file with substantive evidence now. Work in small tested increments.";
		} else if (count === 22 || count === 30 || count % 20 === 0) {
			note = "Check the actual output path now. Finish and validate a complete first delivery before further refinement. Preserve the last working version.";
		}
		if (note) return { content: [...event.content, { type: "text" as const,
			text: "[Harness workflow reminder after action " + count + "] " + note }] };
	});

	pi.on("before_agent_start", (event) => {
		event.systemPromptOptions.cwd = WORKDIR;
	});
}
