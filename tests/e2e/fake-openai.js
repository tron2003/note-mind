'use strict';

/**
 * A minimal OpenAI-compatible server for end-to-end tests.
 *
 * Implements exactly what NoteMind calls: POST /v1/chat/completions (with
 * and without stream) and POST /v1/embeddings. Embeddings are a hashed bag
 * of words, so notes that share vocabulary are "related" deterministically.
 */

const http = require('http');
const crypto = require('crypto');

const DIM = 64;

function embed(text) {
  const v = new Array(DIM).fill(0);
  for (const w of String(text).toLowerCase().match(/[a-z0-9]+/g) || []) {
    const h = parseInt(crypto.createHash('md5').update(w).digest('hex').slice(0, 8), 16);
    v[h % DIM] += 1;
  }
  const n = Math.sqrt(v.reduce((a, b) => a + b * b, 0)) || 1;
  return v.map((x) => x / n);
}

function start(answer = 'Backpressure pauses the Kafka partitions [1].') {
  const calls = { chat: 0, embeddings: 0, lastPrompt: '' };
  const server = http.createServer((req, res) => {
    let body = '';
    req.on('data', (c) => { body += c; });
    req.on('end', () => {
      let json = {};
      try { json = JSON.parse(body || '{}'); } catch (_) { /* ignore */ }

      if (req.url.endsWith('/embeddings')) {
        calls.embeddings += 1;
        const input = Array.isArray(json.input) ? json.input : [json.input];
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({
          data: input.map((t, i) => ({ index: i, embedding: embed(t) })),
        }));
        return;
      }

      if (req.url.endsWith('/chat/completions')) {
        calls.chat += 1;
        const msgs = json.messages || [];
        calls.lastPrompt = msgs.length ? msgs[msgs.length - 1].content : '';
        if (!json.stream) {
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ choices: [{ message: { content: 'OK' } }] }));
          return;
        }
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        const pieces = answer.match(/.{1,12}/g);
        let i = 0;
        const tick = () => {
          if (i < pieces.length) {
            res.write(`data: ${JSON.stringify({ choices: [{ delta: { content: pieces[i] } }] })}\n\n`);
            i += 1;
            setTimeout(tick, 15);
          } else {
            res.end('data: [DONE]\n\n');
          }
        };
        tick();
        return;
      }

      res.writeHead(404);
      res.end();
    });
  });

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({
        url: `http://127.0.0.1:${port}/v1`,
        calls,
        close: () => new Promise((r) => server.close(r)),
      });
    });
  });
}

module.exports = { start, embed };
