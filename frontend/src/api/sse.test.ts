import { parseSSE } from "./sse";

function stream(chunks: string[]) {
  const enc = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(c) {
      chunks.forEach((x) => c.enqueue(enc.encode(x)));
      c.close();
    },
  });
}

test("events split across chunks are reassembled", async () => {
  const events = [];
  const s = stream([
    'event: conversation\ndata: {"type":"conversation","id":"conv-1"}\n\nevent: texte\ndata: {"type":"te',
    'xte","texte":"Bon"}\n\n',
    'event: texte\r\ndata: {"type":"texte","texte":"jour"}\r\n\r\n',
  ]);
  for await (const e of parseSSE(s)) events.push(e);
  expect(events).toEqual([
    { type: "conversation", id: "conv-1" },
    { type: "texte", texte: "Bon" },
    { type: "texte", texte: "jour" },
  ]);
});

test("an unreadable event is skipped, the stream goes on", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  const events = [];
  const s = stream([
    'data: {"type":"texte","texte":"a"}\n\ndata: {tronqué\n\n',
    'data: {"type":"texte","texte":"b"}\n\n',
  ]);
  for await (const e of parseSSE(s)) events.push(e);
  expect(events).toEqual([
    { type: "texte", texte: "a" },
    { type: "texte", texte: "b" },
  ]);
  expect(warn).toHaveBeenCalledOnce();
  warn.mockRestore();
});
