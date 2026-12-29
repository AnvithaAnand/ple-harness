const assert = require("node:assert/strict");
const {test} = require("node:test");
const {compact, estimate, count, LIMIT, HEADROOM, guard} = require("../context-budget.cjs");
function sample() {
  const messages = [{role:"system",content:"Use the supplied paths."},
    {role:"user",content:[{type:"text",text:"Make an engineering model in work/submission/out.ifc."}]}];
  for(let i=0; i<6; i++){
    const id="id"+i;
    const arg={path:"notes/"+i+".md",offset:3,limit:500};
    messages.push({role:"assistant",content:null,reasoning:" abc".repeat(2900),
      tool_calls:[{id,type:"function",function:{name:"read",arguments:JSON.stringify(arg)}}]},
      {role:"tool",tool_call_id:id,content:"header\n"+" detail".repeat(5000)+"\nend"});
  }
  return {model:"gpt-oss-120b",messages,tools:[],max_completion_tokens:3072};
}
test("keep assignment, call and result identifiers, arguments and original session",()=>{
  const raw=sample(), snapshot=structuredClone(raw), out=compact(raw);
  assert.deepEqual(raw,snapshot);
  assert.deepEqual(out.messages.slice(0,2),raw.messages.slice(0,2));
  assert.equal(out.messages.length,raw.messages.length);
  for(let i=2;i<out.messages.length;i+=2) {
    const m=out.messages[i];
    assert.deepEqual(m.tool_calls,raw.messages[i].tool_calls);
    assert.equal(m.tool_calls[0].id,out.messages[i+1].tool_call_id);
    assert(!("reasoning" in m));
  }
  assert(count(out.messages[3].content)<count(out.messages.at(-1).content));
  assert(count(out.messages.at(-1).content)<1100);
  assert(estimate(out)+out.max_completion_tokens<=LIMIT-HEADROOM);
});
test("compact previous writes, retain target and do not touch active tool input",()=>{
  const raw=sample(),fn=raw.messages[2].tool_calls[0].function;
  fn.name="write";fn.arguments=JSON.stringify({path:"out/new file.txt",content:" x".repeat(8000)});
  const out=compact(raw);
  const args=JSON.parse(out.messages[2].tool_calls[0].function.arguments);
  assert.equal(args.path,"out/new file.txt");
  assert(args.content.length<150);
  assert(JSON.parse(fn.arguments).content.length===16000);
});
test("guard aborts an irreducible request without discarding the assignment",()=>{
  const raw=sample();raw.messages[1].content[0].text=" unchanged".repeat(9000);
  let aborted=0;
  const context={abort(){aborted++}};
  for(let i=0;i<2;i++)assert.equal(guard(raw,context),undefined);
  assert.equal(aborted,2);
  assert.equal(raw.messages[1].content[0].text.length,90000);
});
test("bound multi-block output, allow special text and leave other models untouched",()=>{
  const raw=sample();
  raw.messages.at(-1).content=[{type:"text",text:"<|endoftext|> data".repeat(700)}];
  const bounded=guard(raw,{abort(){assert.fail()}});
  assert(count(bounded.messages.at(-1).content[0].text)<1100);
  raw.model="another-model";
  assert.equal(compact(raw),raw);
});
