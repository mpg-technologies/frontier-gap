// Stands in for the key proxy and the provider: answers both APIs from a script and logs what each request asked for.
// The first argument is a JSON list of {stop, text, input, output, tool} or {status, message}; its last entry repeats.
import { appendFileSync } from "node:fs";
import http from "node:http";

const script = JSON.parse(process.argv[2]);
let n = 0;

function openai(p, r, s) {
  const chunk = (delta, finish_reason, usage) => `data: ${JSON.stringify({ id: `gen-1-x${n}`, object: "chat.completion.chunk",
    created: 1, model: p.model, choices: [{ index: 0, delta, finish_reason }], ...(usage ? { usage } : {}) })}\n\n`;
  const usage = { prompt_tokens: s.input, completion_tokens: s.output, total_tokens: s.input + s.output };
  const call = { index: 0, id: `c${n}`, type: "function", function: { name: "bash", arguments: JSON.stringify({ command: s.tool }) } };
  r.end(chunk({ role: "assistant", content: s.text }, null) + (s.tool ? chunk({ tool_calls: [call] }, null) : "")
    + chunk({}, s.stop, usage) + "data: [DONE]\n\n");
}

function anthropic(p, r, s) {
  const message = { id: `m${n}`, type: "message", role: "assistant", model: p.model, content: [], stop_reason: null,
    stop_sequence: null, usage: { input_tokens: s.input, output_tokens: 1 } };
  const events = [["message_start", { message }], ["content_block_start", { index: 0, content_block: { type: "text", text: "" } }],
    ["content_block_delta", { index: 0, delta: { type: "text_delta", text: s.text } }], ["content_block_stop", { index: 0 }],
    ["message_delta", { delta: { stop_reason: s.stop, stop_sequence: null }, usage: { output_tokens: s.output } }], ["message_stop", {}]];
  r.end(events.map(([type, d]) => `event: ${type}\ndata: ${JSON.stringify({ type, ...d })}\n\n`).join(""));
}

http.createServer((q, r) => {
  let body = "";
  q.on("data", (d) => (body += d));
  q.on("end", () => {
    const chat = q.url.includes("/chat/completions");
    if (!chat && !/\/v1\/messages(\?|$)/.test(q.url)) {
      r.writeHead(200, { "content-type": "application/json" });
      return r.end('{"input_tokens":10}');
    }
    const p = JSON.parse(body);
    const s = { text: "done", input: 1000, output: 5, stop: chat ? "stop" : "end_turn", ...script[Math.min(n, script.length - 1)] };
    n += 1;
    appendFileSync("/home/agent/requests.jsonl", JSON.stringify({ limit: p.max_tokens ?? p.max_completion_tokens,
      provider: p.provider, last: JSON.stringify(p.messages.at(-1)).slice(0, 400) }) + "\n");
    if (s.status) {
      r.writeHead(s.status, { "content-type": "application/json" });
      return r.end(JSON.stringify({ error: { message: s.message, code: s.status } }));
    }
    r.writeHead(200, { "content-type": "text/event-stream" });
    (chat ? openai : anthropic)(p, r, s);
  });
}).listen(80, () => appendFileSync("/home/agent/ready", ""));
