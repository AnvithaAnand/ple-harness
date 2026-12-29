// Apache-2.0. Bound the serialized Chat Completions request, not the files on disk.
const {encode,decode} = require("gpt-tokenizer/encoding/o200k_base");
const count = text => encode(text, {disallowedSpecial:new Set()}).length;
const cost = value => count(JSON.stringify(value));
const LIMIT = 8000;
const HEADROOM = 320;

function estimate(body) {
  // Keep all framing, definitions and arguments in the estimate. The extra
  // allowance covers chat wrappers in the provider's own serialization.
  return 80 + cost(body.tools || []) +
    body.messages.reduce((n, m) => n + cost(m) + 5, 0);
}

function clip(text, size, label) {
  if (typeof text !== "string") return text;
  const t = encode(text, {disallowedSpecial:new Set()});
  if (t.length <= size) return text;
  const tail = size >= 100 ? Math.floor(size / 5) : 0;
  return decode(t.slice(0,size-tail)) + "\n[" + label +
    " shortened. Use a targeted read for omitted data.]\n" +
    (tail ? decode(t.slice(-tail)) : "");
}

function compact(body) {
  if (body.model !== "gpt-oss-120b" || !Array.isArray(body.messages)) return body;
  const out = structuredClone(body);
  const results = out.messages.filter(m => m.role === "tool");
  const calls = new Map();
  for (const m of out.messages) {
    if (m.role !== "assistant") continue;
    // Only affects outgoing history. No change to the live tool invocation.
    for (const k of ["reasoning","reasoning_content","reasoning_text","reasoning_details"]) delete m[k];
    for (const call of m.tool_calls || []) calls.set(call.id,call.function);
  }
  const originals = results.map(r => r.content);
  for (const [old,prior,last] of [[155,380,1050],[65,190,850],[18,65,620],[0,0,350]]) {
    results.forEach((r,i) => {
      const age = results.length - i - 1;
      const fn = calls.get(r.tool_call_id);
      const amount = age === 0 ? last : age === 1 ? prior : old;
      const raw = originals[i];
      const label = (fn?.name || "tool") + " result";
      r.content = typeof raw === "string" ? clip(raw,amount,label) : raw;
      if (Array.isArray(raw)) {
        let remaining = amount;
        r.content = raw.map(part => {
          if (part.type !== "text") return part;
          const text = clip(part.text,remaining,label);
          remaining = Math.max(0,remaining-count(text));
          return {...part,text};
        });
      }
      if (!fn || !fn.arguments) return;
      // Retain IDs, names, paths, offsets and read arguments exactly. Avoid
      // replaying whole generated source files as write/edit arguments.
      let args;
      try { args = JSON.parse(fn.arguments); } catch { return; }
      if (fn.name === "write" && typeof args.content === "string" && count(args.content)>220) {
        args.content = "[previous write body omitted; inspect saved file]";
        fn.arguments = JSON.stringify(args);
      }
      if (fn.name === "edit" && Array.isArray(args.edits) && cost(args.edits)>220) {
        args.edits = args.edits.map(() => ({oldText:"[prior edit]",newText:"[see saved file]"}));
        fn.arguments = JSON.stringify(args);
      }
      if (fn.name === "bash" && typeof args.command === "string" && count(args.command)>210) {
        const paths = [...new Set(args.command.match(/(?:\/|\.{0,2}\/)?[\w.-]+(?:\/[\w.-]+)*\.[A-Za-z0-9]{1,10}\b/g) || [])];
        args.command = clip(args.command,85,"previous command") + "\n# " + paths.join(" ");
        fn.arguments = JSON.stringify(args);
      }
    });
    if (estimate(out) <= 5780) break;
  }
  const budget = LIMIT - HEADROOM - estimate(out);
  const field = "max_tokens" in out ? "max_tokens" : "max_completion_tokens";
  out[field] = Math.max(1,Math.min(out[field] || 3072,3072,budget));
  out.reasoning_effort = "low";
  return out;
}
// Pi catches extension errors and otherwise falls back to the original payload.
// Cancel the active turn explicitly when even the mandatory content cannot fit.
function guard(body, ctx) {
  if (body?.model !== "gpt-oss-120b") return body;
  try {
    const out = compact(body);
    const reserve = out.max_completion_tokens ?? out.max_tokens;
    if (reserve >= 128 && estimate(out)+reserve <= LIMIT-HEADROOM) return out;
  } catch { /* fail closed below */ }
  console.error("Request exceeds safe token budget or could not be counted; stopping turn.");
  ctx.abort();
}
module.exports = {compact, estimate, count, LIMIT, HEADROOM, guard};
