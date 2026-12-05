import { createReadStream, readFileSync, statSync } from 'node:fs';
import { createServer, request as backendRequest } from 'node:http';
import { resolve, extname, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const port = 5174;
const backendPort = 8766;
const site = fileURLToPath(new URL('../frontend/dist', import.meta.url));
const config = fileURLToPath(new URL('../knowledgebase/config/.env', import.meta.url));
const token = readFileSync(config, 'utf8').match(/^KB_ACCESS_TOKEN=(.+)$/m)?.[1].trim();
if (!token) throw new Error('找不到知识库本地访问凭据');

const hosts = new Set([`127.0.0.1:${port}`, `localhost:${port}`]);
const contentTypes = new Map([
  ['.html', 'text/html; charset=utf-8'],
  ['.js', 'text/javascript; charset=utf-8'],
  ['.css', 'text/css; charset=utf-8'],
  ['.svg', 'image/svg+xml'],
]);

const server = createServer((req, res) => {
  const { host, origin } = req.headers;
  if (!hosts.has(host) || (origin && origin !== `http://${host}`) || req.headers['sec-fetch-site'] === 'cross-site') {
    res.writeHead(403).end('Forbidden');
    return;
  }

  const pathname = new URL(req.url, `http://${host}`).pathname;
  if (pathname.startsWith('/api/')) {
    const upstream = backendRequest({
      hostname: '127.0.0.1',
      port: backendPort,
      path: req.url,
      method: req.method,
      headers: { ...req.headers, host: `127.0.0.1:${backendPort}`, 'x-kb-token': token },
    }, (response) => {
      res.writeHead(response.statusCode, response.headers);
      response.pipe(res);
    });
    upstream.on('error', () => {
      if (res.headersSent) res.destroy();
      else res.writeHead(502).end('知识库后端不可用');
    });
    req.on('aborted', () => upstream.destroy());
    res.on('close', () => {
      if (!res.writableEnded) upstream.destroy();
    });
    req.pipe(upstream);
    return;
  }

  if (!['GET', 'HEAD'].includes(req.method)) {
    res.writeHead(405).end();
    return;
  }
  const file = resolve(site, pathname === '/' ? 'index.html' : `.${pathname}`);
  try {
    if (!file.startsWith(`${site}${sep}`) || !statSync(file).isFile()) {
      res.writeHead(404).end();
      return;
    }
  } catch {
    res.writeHead(404).end();
    return;
  }
  res.writeHead(200, { 'content-type': contentTypes.get(extname(file)) ?? 'application/octet-stream' });
  if (req.method === 'HEAD') res.end();
  else createReadStream(file).on('error', () => res.destroy()).pipe(res);
});

server.listen(port, '127.0.0.1', () => console.log(`知序网页入口：http://127.0.0.1:${port}`));
