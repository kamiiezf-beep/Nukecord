/**
 * Minimal RFC 6455 WebSocket server.
 *
 * The bench runs on a stock Node install with no `ws` package, and the bridge
 * only needs text frames from a single trusted client, so this implements the
 * subset the extension actually uses: upgrade handshake, masked client frames,
 * ping/pong, close, and unfragmented text payloads.
 */
const crypto = require("node:crypto");
const { EventEmitter } = require("node:events");

const GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
const MAX_PAYLOAD = 1 << 20; // the extension refuses anything over 1 MB

class Socket extends EventEmitter {
  constructor(socket, request) {
    super();
    this.socket = socket;
    this.request = request;
    this.open = true;
    this.buffer = Buffer.alloc(0);
    this.fragments = [];
    this.fragmentOpcode = 0;

    socket.on("data", (chunk) => this.#onData(chunk));
    socket.on("close", () => this.#onClose());
    socket.on("error", (error) => this.#onClose(error));
  }

  #onClose(error) {
    if (!this.open) return;
    this.open = false;
    this.emit("close", error);
  }

  #onData(chunk) {
    this.buffer = Buffer.concat([this.buffer, chunk]);
    for (;;) {
      const frame = this.#readFrame();
      if (!frame) return;
      this.#handleFrame(frame);
    }
  }

  #readFrame() {
    const buf = this.buffer;
    if (buf.length < 2) return null;

    const fin = (buf[0] & 0x80) !== 0;
    const opcode = buf[0] & 0x0f;
    const masked = (buf[1] & 0x80) !== 0;
    let length = buf[1] & 0x7f;
    let offset = 2;

    if (length === 126) {
      if (buf.length < offset + 2) return null;
      length = buf.readUInt16BE(offset);
      offset += 2;
    } else if (length === 127) {
      if (buf.length < offset + 8) return null;
      const big = buf.readBigUInt64BE(offset);
      if (big > BigInt(MAX_PAYLOAD)) {
        this.close(1009, "payload too large");
        return null;
      }
      length = Number(big);
      offset += 8;
    }

    if (length > MAX_PAYLOAD) {
      this.close(1009, "payload too large");
      return null;
    }

    let mask = null;
    if (masked) {
      if (buf.length < offset + 4) return null;
      mask = buf.subarray(offset, offset + 4);
      offset += 4;
    }

    if (buf.length < offset + length) return null;

    const payload = Buffer.from(buf.subarray(offset, offset + length));
    if (mask) for (let i = 0; i < payload.length; i++) payload[i] ^= mask[i & 3];

    this.buffer = buf.subarray(offset + length);
    return { fin, opcode, payload };
  }

  #handleFrame({ fin, opcode, payload }) {
    if (opcode === 0x8) {
      this.close(1000, "bye");
      return;
    }
    if (opcode === 0x9) {
      this.#send(0xa, payload);
      return;
    }
    if (opcode === 0xa) {
      this.emit("pong", payload);
      return;
    }

    if (opcode === 0x0) {
      this.fragments.push(payload);
      if (!fin) return;
      const joined = Buffer.concat(this.fragments);
      const type = this.fragmentOpcode;
      this.fragments = [];
      this.fragmentOpcode = 0;
      if (type === 0x1) this.emit("message", joined.toString("utf8"));
      return;
    }

    if (!fin) {
      this.fragmentOpcode = opcode;
      this.fragments = [payload];
      return;
    }

    if (opcode === 0x1) this.emit("message", payload.toString("utf8"));
  }

  #send(opcode, payload) {
    if (!this.open) return false;
    const length = payload.length;
    let header;
    if (length < 126) {
      header = Buffer.alloc(2);
      header[1] = length;
    } else if (length < 65536) {
      header = Buffer.alloc(4);
      header[1] = 126;
      header.writeUInt16BE(length, 2);
    } else {
      header = Buffer.alloc(10);
      header[1] = 127;
      header.writeBigUInt64BE(BigInt(length), 2);
    }
    header[0] = 0x80 | opcode;
    try {
      this.socket.write(Buffer.concat([header, payload]));
      return true;
    } catch {
      this.#onClose();
      return false;
    }
  }

  send(text) {
    return this.#send(0x1, Buffer.from(String(text), "utf8"));
  }

  ping(payload = Buffer.alloc(0)) {
    return this.#send(0x9, payload);
  }

  close(code = 1000, reason = "") {
    if (!this.open) return;
    const payload = Buffer.alloc(2 + Buffer.byteLength(reason));
    payload.writeUInt16BE(code, 0);
    payload.write(reason, 2);
    this.#send(0x8, payload);
    this.open = false;
    try {
      this.socket.end();
    } catch {
      // already gone
    }
    this.emit("close");
  }
}

/**
 * Accept an HTTP upgrade request and return the live socket.
 * Returns null when the request is not a valid WebSocket handshake.
 */
function accept(request, socket, head) {
  const key = request.headers["sec-websocket-key"];
  if (!key) {
    socket.destroy();
    return null;
  }
  const acceptKey = crypto.createHash("sha1").update(key + GUID).digest("base64");
  socket.write(
    [
      "HTTP/1.1 101 Switching Protocols",
      "Upgrade: websocket",
      "Connection: Upgrade",
      `Sec-WebSocket-Accept: ${acceptKey}`,
      "",
      "",
    ].join("\r\n"),
  );
  const ws = new Socket(socket, request);
  if (head && head.length) ws.buffer = Buffer.from(head);
  return ws;
}

module.exports = { accept };
