# Pressure

A fast, memory-efficient web framework for [Blood](https://blood-lang.org): routes, groups,
middleware and a reactor-based runtime.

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

> Pressure is v0.1 on a pre-alpha language: Blood itself has no backward compatibility before
> 1.0, and its TLS/crypto is unaudited. Don't put it in front of untrusted traffic yet.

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
| Route group | `let v1 = e.group("/v1"); v1.use(auth); ...; e.mount(move v1)` |
| 404 / 405 handlers | `e.no_route(h)` / `e.no_method(h)` |
| Path and query params | `c.param("id")`, `c.query("q")`, `c.default_query("q", "x")` |
| Headers, cookies, client IP | `c.header(..)`, `c.cookie(..)`, `c.client_ip()` |
| Bind a JSON body | `let v: T = c.bind_json<S, T>()?` |
| Write a response | `c.json`, `c.text`, `c.html`, `c.data`, `c.redirect` |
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

Built in: `pressure.cors_any<S>()`, `pressure.secure_headers<S>()` and
`pressure.request_id<S>()`.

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

`pressure.Config` also carries the `http` connection limits: max body and head size, header
count, idle, read and write timeouts, and requests per keep-alive connection.

## Handlers that need effects

Blood function pointers cannot declare `needs`, so handlers stay pure: they compute on the
request and the state. For routes that must touch files, a database or a log, run the app
inside an `http.App` layer. The layer can declare `needs`, so it answers those routes itself and
hands the rest to Pressure with `app.register(mut b)` and `app.respond(mut req)` (see
`pressure/adapter.blood`).

## Layout

```
pressure/          the library: engine, context, router glue, server, adapter, middleware, tests
examples/hello     a small JSON + HTML app        blood build hello.main -o hello.exe
examples/multicore one worker per CPU             blood build multicore.main -o multicore.exe
examples/bench     benchmarks + zero-allocation tests   blood bench examples/bench
examples/loadgen   a keep-alive load generator    loadgen <port> <path> <conns> <reqs-per-conn>
```

`blood test` runs every test, and `blood lint` should report 0 findings.

## Not yet

- An access logger. Handlers can't do I/O, so logging belongs in an `http.App` layer for now.
- Panic recovery. A Blood trap ends the process by design, so use recoverable failures in
  handlers instead of `v[i]` on untrusted input.
- WebSockets, SSE and streaming bodies. `http` has all three, but Pressure doesn't expose them
  yet.
- Multi-core serving on Windows, which has no `SO_REUSEPORT` load balancing.
