# Pressure

[![ci](https://github.com/IgorAnton/Pressure/actions/workflows/ci.yml/badge.svg)](https://github.com/IgorAnton/Pressure/actions/workflows/ci.yml)

A fast, memory-efficient web framework for [Blood](https://blood-lang.org): routes, groups,
middleware and a reactor-based runtime.

Documentation: **[igoranton.github.io/Pressure](https://igoranton.github.io/Pressure/)**

```blood
namespace app

pub struct State { pub visits: std.sync.Atomic<u64> }

@derive(std.Json)
pub struct Greeting { pub message: str, pub visit: u64 }

priv fn hello(mut c: pressure.Ctx<State>, s: State) {
    let n: u64 = s.visits.fetch_add(1, .Relaxed) + 1
    c.json(200, Greeting { message: "hello ${c.param("name")}", visit: n })
}

pub fn main() -> u8 needs { std.sys.Stdio } {
    let e = pressure.Engine.new(State { visits: std.sync.Atomic.new(0u64) })
    e.get("/hello/:name", hello)
    let app = e.build() catch { err => { std.sys.Stdio.eprintln("${err}"); return 1 } }
    let r = try { provide { std.sys.Host } { pressure.run(move app, pressure.Config { port: 8080 })? } }
    if r is .Err(err) { std.sys.Stdio.eprintln("${err}"); return 1 }
    0
}
```

> Pressure is pre-1.0, on a pre-alpha language: Blood itself has no backward compatibility before
> 1.0, and its TLS/crypto is unaudited. Don't put it in front of untrusted traffic yet.

## Install

Pressure needs Blood 0.0.28 and Clang 16 or newer. In your package:

```sh
blood pkg add github:IgorAnton/Pressure@v0.7.0 --path pressure --caps .Clock,.Env,.Fs,.Net,.Process,.Random,.Scheduler,.Stdio
```

Blood then asks you to approve what Pressure's own dependencies may touch: it prints the grants
and changes nothing. Add them to your `package.blood` (or `workspace.blood`), then run
`blood pkg lock`:

```blood
Package {
    name: "app"
    deps: [
        Dep {
            name: "pressure"
            source: .Git { url: "https://github.com/IgorAnton/Pressure", tag: "v0.7.0", path: "pressure" }
            caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]
        }
    ]
    grants: [
        Grant { via: ["pressure", "http"], source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Grant { via: ["pressure", "http", "schedule"], source: .Blood, caps: [.Clock] }
        Grant { via: ["pressure", "tls"], source: .Blood, caps: [.Fs] }
        Grant { via: ["pressure", "http", "tls.io"], source: .Blood, caps: [.Fs, .Net] }
    ]
}

```

To use `http` types yourself (for example an `http.Exchange` layer for [effects](#effects)),
add `Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }`
and remove the `["pressure", "http"]` grant: Blood refuses a grant for a direct dependency.

## Why it is fast

- **Built on `http`'s reactor:** epoll, kqueue or IOCP, and io_uring on Linux. HTTP/1.1
  parsing is zero-copy, keep-alive and pipelining are supported, and every phase has a hard
  timeout.
- **Compiled radix-trie router:** static routes come first, with an FNV hash table for large
  route sets. `/users/:id` captures are byte spans into the request buffer, so routing does not
  allocate.
- **Zero heap allocations per warm request:** every shard pools its request, response, header
  and key buffers, and the response is written straight into the connection's send buffer. The
  tests in `examples/bench` assert this for plaintext, JSON, params plus query, and 404s.
- **Shared-nothing multi-core:** `run_worker` gives each CPU its own reactor, listener
  (`SO_REUSEPORT`) and app, so workers never contend on a lock.

### Numbers (Windows 11, 22-core laptop)

| What | Result |
|---|---|
| Warm request, in-process (route, middleware, handler, serialize) | ~530 ns plaintext, ~580 ns JSON, ~910 ns for a 3-param group route |
| Heap allocations per warm request | 0 |
| Peak RSS during the benchmark | ~4 MiB |
| Idle server memory | ~5 MB working set |
| One reactor over loopback TCP (`examples/loadgen`, 64 keep-alive connections) | ~37,000 req/s |

The TCP figure is one reactor, with the load generator competing for the same CPU. Windows has
no `SO_REUSEPORT`, so multi-core serving only applies on Linux and macOS.

## API at a glance

| Task | Pressure |
|---|---|
| New engine | `pressure.Engine.new(state)` |
| Register a route | `e.get("/users/:id", h)` (also `post`, `put`, `patch`, `delete`, `head`, `options`, `any`) |
| Route with its own middleware | `e.handle_chain(.Get, path, [mw, h])` |
| Global middleware | `e.use(mw)` |
| CORS, security headers, request ids | `e.cors(pressure.Cors { .. })`, `e.security_headers(..)`, `e.request_ids(..)` (also on groups) ([Built-in middleware](#built-in-middleware)) |
| Route group | `let v1 = e.group("/v1"); v1.use(auth); ...; e.mount(move v1)` |
| 404 / 405 handlers | `e.no_route(h)` / `e.no_method(h)` |
| Path and query params | `c.param("id")`, `c.query("q")`, `c.default_query("q", "x")` |
| Headers, cookies, client IP | `c.header(..)`, `c.cookie(..)`, `c.client_ip()` |
| Bind a JSON body or a form | `let v: T = c.bind_json<S, T>()?` / `c.bind_form<S, T>()?` |
| Run an effect | `c.perform_op(op, input, then)` with a typed `pressure.Op<I, O>` ([Effects](#effects)) |
| Write a response | `c.json`, `c.text`, `c.html`, `c.render` ([HTML pages](#html-pages)), `c.data`, `c.redirect`, `c.see_other` |
| Control the chain | `c.next(s)`, `c.abort()`, `c.abort_with_status(401)` |
| Request-scoped keys | `c.set("k", "v")` / `c.get("k")` |
| In-memory testing | `pressure.Shard.new(app).call(.Get, "/path")` |

Handlers are plain functions: `fn(mut pressure.Ctx<S>, S)`. The second argument is your app
state, borrowed. Put atomics or `std.sync` types in it to share mutable data. Paths use
`:name` and `*catchall` segments, and `{name}` works too. Wrong methods get `405` with `Allow`,
`HEAD` is answered by `GET` routes without a body, and `/path/` redirects to `/path` when only
one of them is registered.

Middleware wraps the rest of the chain:

```blood
priv fn auth(mut c: pressure.Ctx<State>, s: State) {
    if !(c.bearer() is .Some(t) && t == s.token) {
        c.abort_with_status(401)
        return
    }
    c.set("user", "admin")
    c.next(s)
    // runs after the handler
}
```

### Built-in middleware

CORS, security headers and request ids take settings. They're checked when the app is built,
so a typo in a header fails `e.build()` instead of reaching a browser, and a request only
compares strings and copies header lines that are already made.

```blood
e.security_headers(pressure.SecurityHeaders {
    content_security_policy: "default-src 'self'",
    hsts_max_age_s: 63_072_000,       // only once the site is served over HTTPS
})
e.request_ids(pressure.RequestIds { header: "X-Request-Id" })

let api = e.group("/api")
api.cors(pressure.Cors {
    origins: ["https://app.example"],  // empty: every origin, without credentials
    credentials: true,
    expose: ["X-Total"],
})
api.get("/items", list_items)
e.mount(move api)
```

- **`Cors`** answers preflight requests itself (`204`, or `403` for an origin that isn't
  allowed), including on group paths with no `OPTIONS` route, and tags other answers with
  `Access-Control-Allow-Origin` and `Vary: Origin`. Origins it lists are also trusted by the
  [cross-origin check](#security-defaults), so the page can `POST` too. Settings that can't
  work, such as credentials for every origin, fail the build.
- **`SecurityHeaders`** sets `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`
  and `Cross-Origin-Opener-Policy` by default, plus `Content-Security-Policy`,
  `Permissions-Policy` and HSTS when you give them. A header set to `""` is left out.
- **`RequestIds`** echoes an incoming id (letters, digits and `-_.:` only, up to `max_len`)
  and stores it under the key `request_id`.

They run before your own middleware: global ones first, then each group's, for the group's
routes added after the call, at most 8 per route. Your own middleware can keep its settings
in the app state. The older `pressure.cors_any<S>()`, `pressure.secure_headers<S>()`,
`pressure.request_id<S>()` and `pressure.hsts<S>()` still work with `e.use`.

## Runtime

- **`pressure.run(app, config)`** serves on one reactor, with graceful drain
  on Ctrl-C or SIGTERM (`config.drain_ms`).
- **`pressure.run_worker(engine, config)`** runs one worker of a multi-core server. Start one
  per core and race them against `wait_for_shutdown` (see `examples/multicore`):

```blood
provide { std.sys.Host, std.tasks.Tasks = std.tasks.PoolTasks } {
    let n: u64 = pressure.worker_count(cfg)
    race {
        std.tasks.for_n_unordered(n, n) { id => pressure.run_worker(app(id), cfg) catch { _ => () } },
        pressure.wait_for_shutdown()?,
    }
}
```

- **`pressure.serve_processes(config)`** is `serve_stream` on every core, for apps that use
  effects, SSE, WebSockets or streams. It runs one worker process per core under a small
  supervisor (the first process, which runs no handlers, so a crash in one can't take it
  down). The supervisor starts the workers (copies of the same program), restarts any that
  crash, and stops the server with `pressure.WorkersFailed` after more than 10 crashes in a
  minute. The workers share the port through `SO_REUSEPORT`. Each has its own reactor, hub
  and app, and a `publish` in any of them reaches the subscribers in all of them, forwarded
  over loopback UDP. Ctrl-C, or SIGTERM to the supervisor, drains them all (see
  `examples/chat`):

```blood
provide { std.sys.Host, std.tasks.Tasks = std.tasks.PoolTasks, pressure.Effects.None,
          http.SseHub.Memory(http.SseHubConfig {}), pressure.Peers.Udp } {
    provide { pressure.Fanout, chat.Ex } {               // Fanout links the hubs
        pressure.serve_processes(pressure.Config { port: 8080 })?
    }
}
```

  Why processes and not threads: Blood keeps an `http.Exchange` on the thread that provides
  it. What that means for an app: memory is per process, so keep shared state in files or a
  database rather than in layer state. Worker `i` also binds UDP port `config.port + i` on
  127.0.0.1, and events over 60 KB reach only their own process. On WSL2 with 20 cores, 20
  processes idle at about 3 MB each and stop within 0.3 s of Ctrl-C.

`pressure.Config` also carries the `http` connection limits: max body and head size, header
count, idle, read and write timeouts, and requests per keep-alive connection. The defaults
refuse bodies over 1 MiB (`413`), close a connection that hasn't sent a whole request within
60 s, and close one that pauses more than 10 s in the middle of a request (slow-request
attacks).

## Security defaults

Pressure is meant to run behind a reverse proxy (nginx, Caddy) that terminates TLS. Some
things to know:

- **Client addresses.** `http` doesn't report a socket's peer address, so Pressure only knows
  who a client is from the proxy's `X-Forwarded-For`. Set `e.options.trusted_proxies` to the
  number of proxies in front; `c.client_ip()` is then the entry the nearest one added, which
  the client can't forge. With the default `0` it's `""`: an `X-Forwarded-For` a client sends
  directly is never believed.
- **Rate limits.** `e.rate_limit(pressure.RateLimit { per_second: 10, burst: 50 })` gives each
  client a budget of `burst` requests, refilled at `per_second`, and answers the rest with
  `429` and `Retry-After`. Static files, SSE and WebSocket handshakes count; messages on an
  open socket and stream steps don't. It needs `trusted_proxies` (the build fails without
  it). The table is fixed-size and lock-free (8 bytes per slot, 16,384 slots by default), so
  a flood of addresses can't grow memory, and it adds about 170 ns per request. Each process
  counts separately, so with `serve_processes` a client's budget is per worker.
- **Cross-origin requests.** A browser request that changes state (`POST`, `PUT`, `PATCH`,
  `DELETE`, ...) from another site gets `403`, which stops cross-site request forgery without
  tokens. It reads `Sec-Fetch-Site`, which modern browsers send, and falls back to `Origin`.
  WebSocket handshakes from another origin get `403` too (cross-site WebSocket hijacking).
  Requests with neither header come from programs, not browsers, and aren't checked. Allow
  other sites with `e.options.trusted_origins = ["https://app.example.com"]` (or `["*"]`), or
  turn the check off with `e.options.cross_origin_protection = false`. Origins listed in
  `pressure.Cors` are trusted already; with `cors_any()` or `Cors` for every origin, list the
  origins that may change state here. Behind a proxy, pass the
  original `Host` through (`proxy_set_header Host $host`).
- **Request bodies** are capped by `config.limits.max_body`, WebSocket messages at 1 MiB, and
  a WebSocket reader that falls 4 MiB behind is closed.
- **WebSocket messages.** Each socket may send 200 messages at once, refilled at 100 a
  second (pings count too). One that goes over is closed with `1008` (policy violation).
  Change it with `e.options.ws_messages = pressure.WsMessageLimit { per_second: 20, burst: 60 }`,
  or turn it off with `per_second: 0`. It's kept per socket, so `e.rate_limit` (which
  counts handshakes) is what stops a client opening many sockets. When the server closes a
  socket, it waits up to 2 s for the client to close its side, so the client gets the close
  code instead of a reset connection.
- **HSTS.** `pressure.SecurityHeaders { hsts_max_age_s: 63_072_000 }` (or
  `e.use(pressure.hsts<State>())`) tells browsers to use only HTTPS for the site from then
  on. Add it only once the site is served over HTTPS.

## HTTPS for development

```blood
provide { std.sys.Host, tls.Unaudited, pressure.Effects.None, http.SseHub.Memory(http.SseHubConfig {}) } {
    provide { my.Ex, pressure.Streaming } {
        let id = pressure.dev_certificate("localhost")?     // or TlsIdentity.from_files(cert, key)
        pressure.serve_tls(pressure.Config { port: 8443 }, move id)?
    }
}
```

`serve_tls` serves the app over TLS 1.3 using `http`'s TLS server: plain routes, effects,
sessions, SSE and streamed responses all work, and Ctrl-C drains it. `dev_certificate` makes
a P-256 certificate signed by a throwaway local authority, valid for 30 days, so browsers warn
and `curl` needs `-k`. WebSocket upgrades over TLS are refused (`501`) by `http`'s TLS server.
`examples/https` counts visits in a session and streams a response over HTTPS; CI checks it
negotiates TLS 1.3.

This is for development. Blood's TLS is its own code and is marked unaudited, and the
`tls.Unaudited` you provide says so. In production, terminate TLS in a reverse proxy and serve
plain HTTP (with `serve_stream` or `serve_processes`) behind it.

## Cookies, sessions and passwords

```blood
e.secret(pressure.Secret { key: std.sys.Env.var("APP_SECRET") ?? "" })   // 32+ bytes

fn remember(mut c: pressure.Ctx<State>, _s: State) {
    let _ = c.set_signed_cookie("theme", "dark", 86_400)  // readable, but can't be changed
    let _ = c.set_private_cookie("cart", "3 apples")       // can't be read or changed
    let _ = c.session_set("user", "ada")                   // encrypted session cookie
    c.text(200, "${c.signed_cookie("theme") ?? "-"} ${c.session("user") ?? "-"}")
}
```

- **Signed and private cookies.** `set_signed_cookie` adds an HMAC-SHA-256 tag; a changed
  value, a value copied to another cookie name, or an expired one reads back as `.None`.
  `set_private_cookie` encrypts with AES-256-GCM. Both are `HttpOnly`, `SameSite=Lax` and
  `Secure` (set `e.options.secure_cookies = false` for plain HTTP other than `localhost`).
- **Sessions** (`c.session`, `session_set`, `session_remove`, `session_clear`) live in an
  encrypted cookie, written when the request finishes if they changed, for
  `options.session_max_age_s` (7 days). No server-side store is needed, and they work across
  `serve_processes` workers. A cookie holds at most about 3 KB, so store IDs, not records.
- **Key rotation.** `pressure.Secret { key: new, previous: old }` writes with the new key and
  still accepts cookies made with the old one. The build fails with `WeakSecret` if a key is
  shorter than 32 bytes.
- **Passwords and tokens.** Handlers are pure, so these run in an `Effects` layer:
  `pressure.hash_password(pw)` (Argon2id with the OWASP-minimum costs, as a standard PHC
  string), `pressure.verify_password(pw, stored)` (constant-time, and it refuses stored hashes
  asking for over 256 MiB), `pressure.random_token()` (32 random bytes, URL-safe), and
  `pressure.token_digest(token)` (SHA-256, to store instead of the token).
  `pressure/secure_tests.blood` has a login that checks the password in an effect and keeps
  the user in the session.
- **Log-in throttling.** `pressure.Throttle` allows a fixed number of tries per name (an
  account, an email address), then locks it. It needs no client address, so it works without
  a trusted proxy and stops guessing spread over many addresses:

  ```blood
  // In the Effects layer:
  let throttle: pressure.Throttle = pressure.Throttle.new(pressure.ThrottleConfig {})?

  // In log-in, before checking the password:
  let wait: u64 = throttle.attempt(name, pressure.now_ms())
  if wait > 0 { fail pressure.EffectError { message: "too many tries; wait $wait s" } }
  if !pressure.verify_password(password, stored) { fail ... }
  throttle.succeeded(name)
  ```

  By default a name gets 5 tries, then stays locked for 5 minutes after the last one, so a
  guesser gets 5 tries every 5 minutes. `attempt` counts the try before the password is checked,
  so tries sent in parallel can't get past the limit. The table is fixed-size and lock-free
  (8 bytes per slot, 65,536 slots), and hashed with a secret random key, so nobody can work out
  which names share a slot. A locked slot stays locked for every name in it: a collision can
  lock out an innocent name, but never unlock a guessed one. Anyone can lock an account by
  guessing wrong on purpose, which is the usual cost of account lockouts. Each process keeps its
  own table.

Cookies and sessions use `std.crypto`, Blood's own pure implementation. Password hashing goes
through the `crypto.Crypto` service, so you choose the backend where you provide it:
`crypto.Unaudited` (Blood's own code) or a native one such as `crypto.awslc` (AWS-LC). Blood
marks its own cryptography as unaudited, so treat these features as pre-production until it
is.

## Static files

```blood
e.static_dir("/assets", "./public")?   // needs { std.sys.Fs } once, at startup
```

Every file under the directory is read into memory when the app is built (up to
`pressure.MAX_STATIC_BYTES`, 64 MiB), so serving one does no I/O and works on every runtime,
including `run_worker`. Files get their content type, an `ETag` (`If-None-Match` answers
`304`), `Cache-Control` (set it with `e.static_cache(..)`) and `X-Content-Type-Options`.
`index.html` also answers its directory. Dotfiles are skipped, and routes win over files.

## Effects

Blood function pointers cannot declare `needs`, so handlers stay pure. Instead of doing I/O,
a handler asks for it, and the server carries it out:

| In a handler | What happens |
|---|---|
| `c.log("line")` | the line is written to stderr after the response is ready |
| `c.send_file(root, path)` | the file is streamed from disk, with ranges, `ETag` and `Last-Modified`; paths that leave `root` are refused |
| `c.perform("op", input, then)` | your `pressure.Effects` layer runs `op`, then `then(c, state, result)` writes the response (and may perform again, up to 8 times) |

```blood
fn user(mut c: pressure.Ctx<State>, _s: State) {
    c.perform("db.user", c.param("id"), got_user)
}

fn got_user(mut c: pressure.Ctx<State>, _s: State, r: Result<str, str>) {
    match r {
        .Ok(json) => c.json_raw(200, json),
        .Err(msg) => c.text(404, msg),
    }
}

// Your effects: a layer can declare whatever it needs (files, a database, the network).
layer App.Db: pressure.Effects needs { std.sys.Fs } {
    fn perform(op: str, input: str) -> str fails { pressure.EffectError } { ... }
}

// The server: an http.App layer routes with Pressure and carries out the effects.
layer App.Http: http.App needs { std.sys.Fs, std.sys.Stdio, std.sys.Clock, pressure.Effects } fails { pressure.BuildError } {
    let a: pressure.App<State> = app()?
    fn routes(mut b: http.RouterBuilder) fails { http.RouteConflict } { a.register(mut b)? }
    fn handle(mut req: http.Request) -> http.Response { a.respond_io(mut req) }
}

// main: provide { std.sys.Host, App.Db, App.Http } { pressure.serve_io(pressure.Config { port: 8080 })? }
```

Set `e.options.access_log = true` for a `METHOD path status duration` line per request.
Effects are swappable: tests provide a fake `Effects` layer and `std.sys.MemFs`, with no real
database or disk (see `pressure/effects_tests.blood`). The pure runtimes (`run`, `run_worker`)
answer `500` for a route that asks for `send_file` or `perform`. `examples/site` is a complete
notes app built this way.

### Typed effects

`perform` passes text. A `pressure.Op<I, O>` names an operation together with the JSON types it
takes and answers with. Handlers and the effects layer share it, so both sides agree on the
types, and a mismatch is a compile error instead of a runtime decode failure:

```blood
@derive(std.Json)
pub struct NewTodo { pub user: i64, pub text: str }

pub fn add_todo() -> pressure.Op<NewTodo, pressure.Done> { pressure.Op.new("todo.add") }
pub fn list_todos() -> pressure.Op<Owner, Vec<Todo>> { pressure.Op.new("todo.list") }

// A handler performs it and decodes the answer:
fn home(mut c: pressure.Ctx<State>, _s: State) {
    c.perform_op(list_todos(), Owner { user: 1 }, show)
}

fn show(mut c: pressure.Ctx<State>, _s: State, r: Result<str, str>) {
    match list_todos().result(r) {       // Result<Vec<Todo>, str>
        .Ok(todos) => c.json(200, todos),
        .Err(msg) => c.text(500, msg),
    }
}

// The effects layer decodes the input and encodes the answer:
fn perform(op: str, input: str) -> str fails { pressure.EffectError } {
    if list_todos().is(op) { return list_todos().answer(load(list_todos().input(input)?)?) }
    if add_todo().is(op) { return add_todo().answer(insert(add_todo().input(input)?)?) }
    fail pressure.EffectError { message: "no effect named $op" }
}
```

`pressure.Done` is the answer of an operation with nothing to return. An answer that doesn't
decode as `O` reaches the handler as `.Err("bad answer from todo.list: ...")`.

## HTML pages

Pages come from Blood's `html` templates, and `c.render(status, page)` sends one:

```blood
fn layout(title: str, body: html.Html) -> html.Html {
    html"""
    <!DOCTYPE html>
    <html><head><title>$title</title></head>
    <body>$body</body></html>
    """
}

fn hello(mut c: pressure.Ctx<State>, _s: State) {
    let name: str = c.default_query("name", "world")
    let items: Vec<html.Html> = [html"<li>$x</li>" for x in ["milk", "eggs"]]
    c.render(200, layout("Hello", html"<h1 class=\"$name\">Hello, $name!</h1><ul>$items</ul>"))
}
```

- **Escaping by context:** `html"..."` escapes each value for where it lands, whether text,
  attribute, URL, CSS or script. `?name=<script>` shows as text, and a `javascript:` link
  becomes `about:invalid`.
- **Composing:** an `html.Html` value (a layout's body, a list of items) goes in as HTML.
- **Compile-time checks:** templates are plain functions, so a missing value is a compile error,
  and there are no template files to load or parse at runtime.
- **Fails closed:** a malformed template, such as an element left open, renders nothing, and
  `c.render` answers `500` instead of a blank page. To send an empty body on purpose, use
  `c.html`.

## Forms

For HTML form posts (`application/x-www-form-urlencoded`):

| In a handler | What it does |
|---|---|
| `c.bind_form<State, T>()` | decodes the form as `T`, whose fields are `str` or `Option<str>`; a missing required field fails `BindError`; the first of a repeated field wins; at most 64 fields |
| `c.post_form("name")` | one field, or `None` |
| `c.see_other("/path")` | answers `303 See Other`, which sends the browser there with a GET: the answer to a form post |
| `c.flash("Saved.")` | keeps a message in the session for the next page (needs `e.secret`) |
| `c.take_flash()` | that message, or `""`, and forgets it |

```blood
@derive(std.Json)
pub struct TodoForm { pub text: str }

fn add(mut c: pressure.Ctx<State>, _s: State) {
    let form: TodoForm = c.bind_form<State, TodoForm>() catch {
        pressure.BindError { .. } => return c.see_other("/"),
    }
    if form.text.trim().is_empty() {
        let _ = c.flash("A todo needs some text.")
        return c.see_other("/")
    }
    c.perform_op(add_todo(), NewTodo { user: 1, text: form.text.trim() }, added)
}
```

The forms are still plain HTML. Cross-origin protection refuses posts from other sites, so they
need no CSRF tokens. [pressure-todo](https://github.com/IgorAnton/pressure-todo) is a complete
app built with typed effects, forms and sessions on SQLite.

## Live updates (Server-Sent Events)

```blood
fn feed(mut c: pressure.Ctx<State>, _s: State) {
    if c.query("token") != .Some("secret") { return c.abort_with_status(401) }
    c.subscribe("news")                   // keep the stream open, on this topic
    c.sse_event("hello", "welcome")       // sent to this client first
}

fn post(mut c: pressure.Ctx<State>, _s: State) {
    c.publish("news", "item", c.body_text())   // every subscriber gets it
    c.text(202, "queued")
}

e.sse("/feed", feed)
e.post("/news", post)
```

An SSE route runs its middleware and handler once, when the client connects. They may check
auth, run effects (`perform`), then `subscribe`. If they write a normal response instead, the
client gets it and the stream never opens. Code outside handlers, such as an `Effects` layer
or a timer, publishes with `pressure.publish(topic, event, data)`.

Serve it from an `http.Exchange` layer with `pressure.serve_stream`, and provide a hub:

```blood
layer App.Ex: http.Exchange needs { std.sys.Fs, std.sys.Stdio, std.sys.Clock, pressure.Effects, http.SseHub } fails { pressure.BuildError } {
    let a: pressure.App<State> = app()?
    fn routes(mut b: http.RouterBuilder) fails { http.RouteConflict } { a.register(mut b)? }
    fn handle(meta: http.RequestMeta, mut req: http.Request, _body: http.CompletedBody) -> http.Outcome {
        a.respond_exchange(meta, mut req)
    }
}

// provide { std.sys.Host, pressure.Effects.None, http.SseHub.Memory(http.SseHubConfig {}), App.Ex } {
//     pressure.serve_stream(pressure.Config { port: 8080 })?
// }
```

Streams get a keep-alive comment every 15 seconds, and a client that disconnects is
unsubscribed. `serve_stream` also serves everything `serve_io` does (static files, effects,
plain routes), so an app with live updates needs only this one server. Provide
`pressure.Effects.None` when you have no effects layer: Blood does not fill in service defaults
for layers. `examples/site` pushes every new note to all open tabs this way.

## WebSockets

```blood
fn join(mut c: pressure.Ctx<State>, _s: State) {            // the handshake
    if c.query("token") != .Some("secret") { return c.abort_with_status(401) }
    c.subscribe("room:${c.param("room")}")
    c.ws_send("welcome")
}

fn said(mut c: pressure.Ctx<State>, _s: State) {            // every message
    let text: str = c.body_text()
    if text == "/quit" { return c.ws_close() }
    c.publish("room:${c.param("room")}", "msg", text)        // to everyone in the room
}

e.ws("/ws/:room", join, said)
```

Both handlers are ordinary pure handlers, with the group's middleware in front. The handshake
one may refuse by writing a normal response (`401`, ...). The message one gets the message as
the request body, plus the handshake's path, params and query, and answers with `ws_send`,
`publish`, `perform` (effects work here too) or `ws_close`. Topics are shared with SSE: one
`publish` reaches WebSocket and SSE subscribers alike.

`serve_stream` runs WebSockets with no extra setup. It handles the handshake, pings, fragmented
messages (up to 1 MiB), close codes and slow readers (closed past 4 MiB queued). Each message
runs through your Exchange as a `CONNECT` request, which the HTTP parser refuses from the
network, so message handlers can only be reached over a socket. `pressure.serve_stream_until
(config, stop)` also stops when an `Atomic<bool>` turns `true`, which is handy in tests:
`examples/chat/chat_tests.blood` runs two real clients against a real server.

## Streamed responses

For bodies too big to build in memory, or produced over time, a stream route gives a chunked
body built one step at a time:

```blood
fn export(mut c: pressure.Ctx<State>, _s: State) {           // runs once
    c.stream("text/plain; charset=utf-8", "0")             // content type, first cursor
}

fn export_step(mut c: pressure.Ctx<State>, _s: State) {      // runs per chunk
    let i: u64 = std.num.parse_u64(c.cursor()) ?? 0
    c.write("row $i\n")
    if i == 999_999 { c.end_stream() } else { c.set_cursor("${i + 1}") }
}

e.stream("/export", export, export_step)
```

Both are ordinary pure handlers with the group's middleware. The start one may refuse with a
normal response instead of calling `c.stream`. The step one gets the request's path, params
and query, its position in `c.cursor()` (a string it sets with `c.set_cursor`) and its number
in `c.step()`, and may `perform` effects: `examples/site` exports its notes this way, one
`notes.at` lookup per chunk. `c.end_stream()` finishes, `c.wait_stream()` asks again a few
milliseconds later (for data that isn't ready yet).

`serve_stream` runs steps only while the client keeps reading, so a slow client never makes
the server buffer the body. Consecutive small steps are sent together, up to 16 KiB per write:
on WSL2, a million 24-byte steps stream in about 1.2 s with the server at 2.9 MB RSS. To try
stream or WebSocket routes on an `http.TestServer`, provide `pressure.Streaming` inside your
Exchange layer, as `examples/site` does in its test.

## Layout

```
pressure/          the library: engine, context, router glue, server, adapter, middleware, tests
examples/hello     a small JSON + HTML app        blood build hello.main -o hello.exe
examples/multicore one worker per CPU             blood build multicore.main -o multicore.exe
examples/site      static files, effects, live SSE feed, streamed export   blood build site.main -o site.exe, run in examples/site
examples/chat      WebSocket chat rooms, one process per core   blood build chat.main -o chat.exe, run in examples/chat
examples/https     HTTPS with a dev certificate, sessions, streaming   blood build https.main -o https.exe
examples/bench     benchmarks + zero-allocation tests   blood bench examples/bench
examples/loadgen   a keep-alive load generator    loadgen <port> <path> <conns> <reqs-per-conn>
```

`blood test` runs every test, and `blood lint` should report 0 findings.

`pressure/fuzz_tests.blood` throws random input at the code that reads what clients send:
WebSocket frames and fragments, raw HTTP requests through a whole app (routes, parameters,
query strings, cookies, JSON and form bodies, static files), the internal requests behind
WebSocket messages and stream steps, and the events processes forward to each other. Each
property runs 1,500 to 3,000 inputs on every `blood test`. Reach checks fail the test if the
interesting cases never come up (a close frame, a `201`, a static file), so a generator that
drifts can't pass without testing anything. Two things are checked beyond "no trap": a static
route never serves a file outside its folder, and no target or value can add headers to an
internal request. For a longer, coverage-guided search, run one target at a time:

```
blood test pressure -k "fuzz websocket frames" --fuzz 120s --engine vm
blood test pressure -k "fuzz http requests" --seeds 0:20000 --engine native
```

The HTTP target needs the native engine because it uses an in-memory filesystem. When they
were added, every target ran clean: 2 minutes each under `--fuzz` (about 104,000 cases) and
20,000 HTTP seeds. CI fuzzes each target for 20 seconds on Linux.

## Not yet

- Panic recovery. A Blood trap ends the process by design, so use recoverable failures in
  handlers instead of `v[i]` on untrusted input. `serve_processes` restarts a worker that
  dies this way.
- Rate limits shared across processes.
- Multi-core serving on Windows, which has no `SO_REUSEPORT` load balancing.
- A streamed body that waits (`c.stream` returning `.Wait`) is asked again every 5 ms,
  and so is a WebSocket whose send buffer is full. Idle WebSockets, SSE streams and
  events from other processes cost nothing: the serve loop sleeps until a socket is ready.

## License

MIT. See [LICENSE](LICENSE).
