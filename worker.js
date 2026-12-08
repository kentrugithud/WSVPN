import { connect } from "cloudflare:sockets";

const ALLOWED_PORTS = new Set([443, 80, 5222]);

export default {
	async fetch(request) {
		if ((request.headers.get("Upgrade") || "").toLowerCase() !== "websocket")
			return new Response("Expected websocket", { status: 426 });

		const url = new URL(request.url);
		if (url.pathname !== "/apiws") return new Response("Not found", { status: 404 });

		const dst = url.searchParams.get("dst");
		const port = parseInt(url.searchParams.get("port") || "443", 10);
		if (!dst || !ALLOWED_PORTS.has(port)) return new Response("Bad request", { status: 400 });

		const [client, server] = Object.values(new WebSocketPair());
		server.accept();

		let socket;
		try {
			socket = connect({ hostname: dst, port });
		} catch {
			return new Response("Connect failed", { status: 502 });
		}
		const writer = socket.writable.getWriter();
		const reader = socket.readable.getReader();

		server.addEventListener("message", async (e) => {
			try {
				const d = e.data;
				await writer.write(typeof d === "string" ? new TextEncoder().encode(d) : new Uint8Array(d));
			} catch {
				try { server.close(1011, "tcp write failed"); } catch {}
			}
		});
		server.addEventListener("close", () => { try { socket.close(); } catch {} });
		server.addEventListener("error", () => { try { socket.close(); } catch {} });

		(async () => {
			try {
				while (true) {
					const { value, done } = await reader.read();
					if (done) break;
					if (value) server.send(value);
				}
			} catch {} finally {
				try { server.close(); } catch {}
				try { socket.close(); } catch {}
			}
		})();

		return new Response(null, { status: 101, webSocket: client });
	},
};
