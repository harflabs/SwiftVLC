@testable import SwiftVLC
import Darwin
import Foundation
import Synchronization
import Testing

private let streamingResilienceTestsEnabled =
  ProcessInfo.processInfo.environment["SWIFTVLC_NATIVE_SEEK_TESTS"] == "1"

/// Collects the terminal causes a player publishes.
private final class StreamingOutcomes: Sendable {
  private final class Storage: Sendable {
    let causes = Mutex<[PlaybackTerminalCause]>([])
  }

  private let storage = Storage()
  private let task: Task<Void, Never>

  init(_ player: Player) {
    let outcomes = player.terminalOutcomes
    let storage = storage
    task = Task {
      for await outcome in outcomes {
        storage.causes.withLock { $0.append(outcome.cause) }
      }
    }
  }

  var all: [PlaybackTerminalCause] {
    storage.causes.withLock { $0 }
  }

  func cancel() {
    task.cancel()
  }
}

extension Integration {
  /// What a progressive HTTP stream meets in the field, and what the engine
  /// must do about it (patches 0077 and 0078).
  ///
  /// A provider answers the address the app plays with a redirection to a
  /// per-session address. libVLC only remembered the latter, never retried a
  /// refused request, waited for ever on a silent connection, and reported
  /// each of those failures as the end of the media.
  @Suite(
    .serialized, .timeLimit(.minutes(3)),
    .enabled(if: streamingResilienceTestsEnabled, "Requires the engine with patches 0077 and 0078")
  )
  @MainActor struct StreamingResilienceTests {
    private var fixture: Data {
      get throws {
        let url = URL(fileURLWithPath: #filePath)
          .deletingLastPathComponent()
          .deletingLastPathComponent()
          .deletingLastPathComponent()
          .deletingLastPathComponent()
          .appendingPathComponent("Showcase/UITests/iOS/Fixtures/test.mp4")
        return try Data(contentsOf: url)
      }
    }

    private func headlessInstance(_ extra: [String] = []) throws -> VLCInstance {
      try VLCInstance(arguments: VLCInstance.defaultArguments + [
        "--vout=dummy", "--aout=dummy", "--no-hw-dec", "--quiet"
      ] + extra)
    }

    private func startPlayback(_ player: Player, _ server: StreamingPanelServer) async throws {
      try player.play(url: server.url)
      try #require(
        await poll(every: .milliseconds(50), timeout: .seconds(10)) {
          player.state == .playing && player.isSeekable && player.currentTime > .milliseconds(300)
        },
        "Waiting for the redirected stream to play"
      )
    }

    @Test
    func `a seek after the session address was revoked resumes through the original address`() async throws {
      let server = try StreamingPanelServer(data: fixture)
      defer { server.stop() }
      let player = try Player(instance: headlessInstance())
      let outcomes = StreamingOutcomes(player)
      do {
        try await startPlayback(player, server)
        #expect(server.redirects == 1)

        // The open transfer keeps flowing; every new request for the same
        // session address is now refused.
        server.revokeSessions()
        try player.seek(to: .seconds(40), fast: false)

        try #require(
          await poll(every: .milliseconds(50), timeout: .seconds(15)) {
            player.state == .playing && player.currentTime >= .seconds(41)
              && player.currentTime < .seconds(55)
          },
          "Playback did not resume at the seek target: \(server.summary)"
        )
        #expect(server.refusals >= 1, "the revoked address was never asked: \(server.summary)")
        #expect(server.redirects >= 2, "the original address was not asked again: \(server.summary)")
        #expect(outcomes.all.isEmpty)
        #expect(server.misdirected == 0, "a request went to the wrong host: \(server.summary)")
      } catch { outcomes.cancel(); await player.shutdown(); throw error }
      outcomes.cancel()
      await player.shutdown()
    }

    @Test
    func `a passing refusal is retried at the same address when the original address is down`() async throws {
      let server = try StreamingPanelServer(data: fixture)
      defer { server.stop() }
      let player = try Player(instance: headlessInstance())
      let outcomes = StreamingOutcomes(player)
      do {
        try await startPlayback(player, server)

        // The seek and the first attempt to recover from it are refused,
        // and nothing answers at the original address any more. The session
        // address is healthy again right after.
        server.takeOriginDown()
        server.refuseSessionRequests(2)
        try player.seek(to: .seconds(40), fast: false)

        try #require(
          await poll(every: .milliseconds(50), timeout: .seconds(15)) {
            player.state == .playing && player.currentTime >= .seconds(41)
              && player.currentTime < .seconds(55)
          },
          "Playback did not resume at the seek target: \(server.summary)"
        )
        #expect(server.redirects == 1)
        #expect(outcomes.all.isEmpty)
        #expect(server.misdirected == 0, "a request went to the wrong host: \(server.summary)")
      } catch { outcomes.cancel(); await player.shutdown(); throw error }
      outcomes.cancel()
      await player.shutdown()
    }

    @Test
    func `a transfer that goes silent is resumed at the byte it stopped at`() async throws {
      let server = try StreamingPanelServer(data: fixture)
      defer { server.stop() }
      let player = try Player(instance: headlessInstance(["--http-stall-timeout=1"]))
      let outcomes = StreamingOutcomes(player)
      do {
        try await startPlayback(player, server)

        // The connection stays open and sends nothing more.
        let stoppedAt = try #require(server.silenceOpenTransfer(), "no transfer was open: \(server.summary)")
        try #require(
          await poll(every: .milliseconds(50), timeout: .seconds(10)) {
            server.requestsSinceSilence.contains { $0.status == 206 }
          },
          "The engine never gave up on the silent connection: \(server.summary)"
        )
        let resumed = server.requestsSinceSilence.first { $0.status == 206 }
        #expect(resumed?.start == stoppedAt)

        // The media behind that byte is played, not skipped and not ended.
        let secondsDelivered = try Double(stoppedAt) / Double(fixture.count) * 60
        try #require(
          await poll(every: .milliseconds(100), timeout: .seconds(30)) {
            player.currentTime >= .seconds(secondsDelivered + 2)
          },
          "Playback did not continue past the stalled transfer: \(server.summary)"
        )
        #expect(player.state == .playing)
        #expect(outcomes.all.isEmpty)
        #expect(server.misdirected == 0, "a request went to the wrong host: \(server.summary)")
      } catch { outcomes.cancel(); await player.shutdown(); throw error }
      outcomes.cancel()
      await player.shutdown()
    }

    @Test
    func `a server that refuses a second connection still serves seeks`() async throws {
      let server = try StreamingPanelServer(data: fixture, connectionLimit: 1)
      defer { server.stop() }
      let player = try Player(instance: headlessInstance())
      let outcomes = StreamingOutcomes(player)
      do {
        try await startPlayback(player, server)
        try player.seek(to: .seconds(40), fast: false)
        try #require(
          await poll(every: .milliseconds(50), timeout: .seconds(15)) {
            player.state == .playing && player.currentTime >= .seconds(41)
              && player.currentTime < .seconds(55)
          },
          "Playback did not resume at the seek target: \(server.summary)"
        )
        #expect(outcomes.all.isEmpty)
        #expect(server.misdirected == 0, "a request went to the wrong host: \(server.summary)")
      } catch { outcomes.cancel(); await player.shutdown(); throw error }
      outcomes.cancel()
      await player.shutdown()
    }

    @Test
    func `a source that cannot be re-established fails instead of ending`() async throws {
      // Slow enough that only a few seconds of media are buffered when the
      // service goes away.
      let server = try StreamingPanelServer(data: fixture, chunkDelayMicroseconds: 60000)
      defer { server.stop() }
      let player = try Player(instance: headlessInstance([
        "--http-stall-timeout=1", "--http-recovery-timeout=1"
      ]))
      let outcomes = StreamingOutcomes(player)
      do {
        try await startPlayback(player, server)
        server.fail()

        try #require(
          await poll(every: .milliseconds(50), timeout: .seconds(40)) { !outcomes.all.isEmpty },
          "Playback never reached a terminal outcome: \(server.summary)"
        )
        #expect(outcomes.all == [.failure(.source)])
        #expect(server.refusals >= 2, "the transfer was not retried: \(server.summary)")
      } catch { outcomes.cancel(); await player.shutdown(); throw error }
      outcomes.cancel()
      await player.shutdown()
    }

    @Test
    func `a redirected stream played to its last byte ends naturally`() async throws {
      let server = try StreamingPanelServer(data: fixture, chunkDelayMicroseconds: 0)
      defer { server.stop() }
      let player = try Player(instance: headlessInstance())
      let outcomes = StreamingOutcomes(player)
      do {
        try await startPlayback(player, server)
        try player.seek(to: .seconds(56), fast: false)
        try #require(
          await poll(every: .milliseconds(50), timeout: .seconds(20)) { !outcomes.all.isEmpty },
          "Playback never reached a terminal outcome: \(server.summary)"
        )
        #expect(outcomes.all == [.naturalEnd])
      } catch { outcomes.cancel(); await player.shutdown(); throw error }
      outcomes.cancel()
      await player.shutdown()
    }
  }
}

/// A provider in miniature: the address the player is given redirects to a
/// per-session address on another host, which serves the file with
/// single-range support.
///
///     origin    GET /movie.mp4              -> 302 to the session host
///     sessions  GET /session/<n>/movie.mp4  -> 200 / 206, or 509 once revoked
///
/// The two hosts are two ports. A request that reaches the wrong one is
/// answered 421, and a connection stays open after an answer without a body,
/// so a client that sends the request for one host down a connection it
/// kept to the other is caught.
final class StreamingPanelServer: Sendable {
  struct Request: Sendable {
    let path: String
    let start: Int
    let status: Int
  }

  private enum Host: Sendable { case origin, sessions }

  private let originFD: Int32
  private let sessionsFD: Int32
  private let clientQueue = DispatchQueue(label: "swiftvlc.panel.clients", attributes: .concurrent)
  private let state = StateBox()

  let url: URL

  /// Redirections issued by the address the player was given.
  var redirects: Int {
    state.mutex.withLock { $0.sessions }
  }

  /// Requests answered with an error status.
  var refusals: Int {
    state.mutex.withLock { $0.requests.count { $0.status >= 400 } }
  }

  /// Requests that reached the host they were not meant for.
  var misdirected: Int {
    state.mutex.withLock { $0.requests.count { $0.status == 421 } }
  }

  var requestsSinceSilence: [Request] {
    state.mutex.withLock { Array($0.requests.dropFirst($0.requestsAtSilence)) }
  }

  var summary: String {
    state.mutex.withLock { state in
      state.requests.map { "\($0.status) \($0.path) @\($0.start)" }.joined(separator: ", ")
    }
  }

  /// Makes every session address issued so far refuse new requests. Open
  /// transfers continue.
  func revokeSessions() {
    state.mutex.withLock { $0.revokedThrough = $0.sessions }
  }

  /// Makes the address the player was given answer 503 from now on.
  func takeOriginDown() {
    state.mutex.withLock { $0.originDown = true }
  }

  /// Makes the session host answer its next requests with 503.
  func refuseSessionRequests(_ count: Int) {
    state.mutex.withLock { $0.passingRefusals = count }
  }

  /// Stops sending on the transfer in progress without closing it. Returns
  /// the offset of the first byte it will never send.
  func silenceOpenTransfer() -> Int? {
    state.mutex.withLock { state in
      guard let transfer = state.transfers.max(by: { $0.key < $1.key }) else { return nil }
      state.silenced.insert(transfer.key)
      state.requestsAtSilence = state.requests.count
      return transfer.value
    }
  }

  /// Takes the whole service down: open transfers are dropped and every
  /// request is answered 503.
  func fail() {
    let clients = state.mutex.withLock { state -> [Int32] in
      state.failed = true
      return Array(state.clients)
    }
    for client in clients {
      shutdown(client, SHUT_RDWR)
    }
  }

  init(data: Data, connectionLimit: Int? = nil, chunkDelayMicroseconds: UInt32 = 30000) throws {
    state.mutex.withLock {
      $0.chunkDelayMicroseconds = chunkDelayMicroseconds
      $0.connectionLimit = connectionLimit
    }
    let origin = try Self.listen()
    let sessions: (fd: Int32, port: UInt16)
    do {
      sessions = try Self.listen()
    } catch {
      close(origin.fd)
      throw error
    }
    originFD = origin.fd
    sessionsFD = sessions.fd
    url = URL(string: "http://127.0.0.1:\(origin.port)/movie.mp4")!

    for (fd, host) in [(origin.fd, Host.origin), (sessions.fd, Host.sessions)] {
      DispatchQueue(label: "swiftvlc.panel.accept").async { [state, clientQueue] in
        Self.acceptLoop(
          socketFD: fd, host: host, sessionsPort: sessions.port, data: data, state: state, clientQueue: clientQueue
        )
      }
    }
  }

  private static func listen() throws -> (fd: Int32, port: UInt16) {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { throw POSIXError(.init(rawValue: errno) ?? .EIO) }

    var reuse: Int32 = 1
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, socklen_t(MemoryLayout<Int32>.size))

    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_port = 0
    address.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

    let bindResult = withUnsafePointer(to: &address) { pointer in
      pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { sockaddrPointer in
        Darwin.bind(fd, sockaddrPointer, socklen_t(MemoryLayout<sockaddr_in>.size))
      }
    }
    var boundAddress = sockaddr_in()
    var boundLength = socklen_t(MemoryLayout<sockaddr_in>.size)
    guard
      bindResult == 0, Darwin.listen(fd, 16) == 0,
      withUnsafeMutablePointer(to: &boundAddress, { pointer in
        pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &boundLength) }
      }) == 0
    else {
      let error = POSIXError(.init(rawValue: errno) ?? .EIO)
      close(fd)
      throw error
    }
    return (fd, UInt16(bigEndian: boundAddress.sin_port))
  }

  deinit {
    stop()
  }

  func stop() {
    let clients = state.mutex.withLock { state -> [Int32]? in
      guard !state.isStopped else { return nil }
      state.isStopped = true
      return Array(state.clients)
    }
    guard let clients else { return }
    for fd in [originFD, sessionsFD] {
      shutdown(fd, SHUT_RDWR)
      close(fd)
    }
    for client in clients {
      shutdown(client, SHUT_RDWR)
    }
  }

  private static func acceptLoop(
    socketFD: Int32,
    host: Host,
    sessionsPort: UInt16,
    data: Data,
    state: StateBox,
    clientQueue: DispatchQueue
  ) {
    while true {
      let client = accept(socketFD, nil, nil)
      if client < 0 {
        return
      }

      var noSignal: Int32 = 1
      setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &noSignal, socklen_t(MemoryLayout<Int32>.size))

      let accepted = state.mutex.withLock { state -> Bool in
        guard !state.isStopped else { return false }
        state.clients.insert(client)
        return true
      }
      guard accepted else {
        close(client)
        return
      }

      clientQueue.async {
        // A connection is kept for as long as its answers carry no body.
        while handle(client: client, host: host, sessionsPort: sessionsPort, data: data, state: state) {}
        _ = state.mutex.withLock { $0.clients.remove(client) }
        shutdown(client, SHUT_RDWR)
        close(client)
      }
    }
  }

  /// Serves one request. Returns whether the connection can take another.
  private static func handle(
    client: Int32, host: Host, sessionsPort: UInt16, data: Data, state: StateBox
  ) -> Bool {
    let request = readRequest(from: client)
    let fields = request.split(whereSeparator: \.isWhitespace)
    guard fields.count >= 2 else { return false }
    let path = String(fields[1])
    let requested = requestedStart(in: request)
    let start = requested ?? 0

    func answer(_ status: Int, _ reason: String, _ headers: [String] = []) -> Bool {
      state.mutex.withLock { $0.requests.append(Request(path: path, start: start, status: status)) }
      let lines = ["HTTP/1.1 \(status) \(reason)"] + headers + ["Content-Length: 0"]
      return send(Data((lines.joined(separator: "\r\n") + "\r\n\r\n").utf8), to: client)
    }

    if state.mutex.withLock({ $0.failed }) {
      return answer(503, "Service Unavailable")
    }

    if path == "/movie.mp4" {
      guard host == .origin else { return answer(421, "Misdirected Request") }
      let session = state.mutex.withLock { state -> Int? in
        guard !state.originDown else { return nil }
        state.sessions += 1
        return state.sessions
      }
      guard let session else { return answer(503, "Service Unavailable") }
      return answer(302, "Found", ["Location: http://127.0.0.1:\(sessionsPort)/session/\(session)/movie.mp4"])
    }

    let parts = path.split(separator: "/")
    guard parts.count == 3, parts[0] == "session", parts[2] == "movie.mp4", let session = Int(parts[1]) else {
      return answer(404, "Not Found")
    }
    guard host == .sessions else { return answer(421, "Misdirected Request") }

    enum Admission { case revoked, busy, unavailable, admitted(Int) }
    let admission = state.mutex.withLock { state -> Admission in
      if state.passingRefusals > 0 {
        state.passingRefusals -= 1
        return .unavailable
      }
      if session <= state.revokedThrough {
        return .revoked
      }
      if let limit = state.connectionLimit, state.transfers.count >= limit {
        return .busy
      }
      state.transferSerial += 1
      state.transfers[state.transferSerial] = start
      return .admitted(state.transferSerial)
    }
    guard case .admitted(let transfer) = admission else {
      if case .unavailable = admission {
        return answer(503, "Service Unavailable")
      }
      return answer(509, "Bandwidth Limit Exceeded")
    }
    defer { state.mutex.withLock { _ = $0.transfers.removeValue(forKey: transfer) } }

    guard start < data.count else {
      return answer(416, "Range Not Satisfiable", ["Content-Range: bytes */\(data.count)"])
    }

    let status = requested == nil ? 200 : 206
    state.mutex.withLock { $0.requests.append(Request(path: path, start: start, status: status)) }
    var headers = [
      status == 200 ? "HTTP/1.1 200 OK" : "HTTP/1.1 206 Partial Content",
      "Accept-Ranges: bytes",
      "Content-Type: video/mp4",
      "Content-Length: \(data.count - start)",
      "Connection: close"
    ]
    if status == 206 {
      headers.append("Content-Range: bytes \(start)-\(data.count - 1)/\(data.count)")
    }
    guard send(Data((headers.joined(separator: "\r\n") + "\r\n\r\n").utf8), to: client) else { return false }

    let chunkDelay = state.mutex.withLock { $0.chunkDelayMicroseconds }
    var offset = start
    while offset < data.count {
      enum Step { case send(Int), wait, stop }
      let step = state.mutex.withLock { state -> Step in
        if state.isStopped || state.failed {
          return .stop
        }
        if state.silenced.contains(transfer) {
          return .wait
        }
        // Committed under the lock `silenceOpenTransfer` takes: the offset
        // it returns includes the chunk that is about to be sent.
        let end = min(offset + 4096, data.count)
        state.transfers[transfer] = end
        return .send(end)
      }
      guard case .send(let end) = step else {
        if case .stop = step {
          return false
        }
        usleep(50000)
        continue
      }

      guard send(data.subdata(in: offset..<end), to: client) else { return false }
      offset = end
      if chunkDelay > 0 {
        usleep(chunkDelay)
      }
    }
    return false
  }

  private static func requestedStart(in request: String) -> Int? {
    for line in request.components(separatedBy: "\r\n") {
      guard line.lowercased().hasPrefix("range:") else { continue }
      let value = line.dropFirst("range:".count).trimmingCharacters(in: .whitespaces)
      guard value.lowercased().hasPrefix("bytes=") else { return nil }
      return Int(value.dropFirst("bytes=".count).prefix { $0 != "-" })
    }
    return nil
  }

  private static func readRequest(from client: Int32) -> String {
    var bytes: [UInt8] = []
    var buffer = [UInt8](repeating: 0, count: 1024)
    while bytes.count < 16 * 1024 {
      let count = recv(client, &buffer, buffer.count, 0)
      guard count > 0 else { break }
      bytes.append(contentsOf: buffer.prefix(count))
      if bytes.count >= 4, bytes.suffix(4).elementsEqual([13, 10, 13, 10]) {
        break
      }
    }
    return String(bytes: bytes, encoding: .utf8) ?? ""
  }

  private static func send(_ data: Data, to client: Int32) -> Bool {
    data.withUnsafeBytes { bytes in
      guard let baseAddress = bytes.baseAddress else { return true }
      var sent = 0
      while sent < bytes.count {
        let result = Darwin.send(client, baseAddress.advanced(by: sent), bytes.count - sent, 0)
        if result < 0, errno == EINTR {
          continue
        }
        guard result > 0 else { return false }
        sent += result
      }
      return true
    }
  }

  private struct State: Sendable {
    var chunkDelayMicroseconds: UInt32 = 30000
    var connectionLimit: Int?
    var isStopped = false
    var failed = false
    var originDown = false
    /// Session requests still to be answered 503.
    var passingRefusals = 0
    var clients: Set<Int32> = []
    var sessions = 0
    var revokedThrough = 0
    var transferSerial = 0
    /// Open transfers and the offset of the next byte each will send.
    var transfers: [Int: Int] = [:]
    var silenced: Set<Int> = []
    var requests: [Request] = []
    var requestsAtSilence = 0
  }

  private final class StateBox: Sendable {
    let mutex = Mutex(State())
  }
}
