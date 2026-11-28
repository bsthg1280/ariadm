import test from "node:test";
import assert from "node:assert/strict";

import {
  buildCliCommand,
  formatBytes,
  formatEta,
  parseHumanSize,
  validateDownloadUrl,
} from "../extension/lib/format.js";
import { countTaskBuckets, filterTasks, sortTasks } from "../extension/lib/filter.js";
import {
  buildEndpointUrl,
  buildRequestHeaders,
  createApiClient,
  isDefaultDaemonUrl,
  validateLoopbackBaseUrl,
} from "../extension/lib/api.js";
import {
  classifyResponse,
  isPlayableStream,
  isSegmentRequest,
  isSubtitleStream,
  mergeStreamLists,
  upsertStreamList,
} from "../extension/lib/streams.js";

test("format helpers: bytes, human size, CLI without cookies/token, URL validation", () => {
  assert.equal(formatBytes(0), "--");
  assert.equal(formatBytes(1024), "1.0 KB");
  assert.equal(formatBytes(1024 * 1024 * 5.5), "5.5 MB");
  assert.equal(formatEta(null), "--");
  assert.equal(formatEta("01:23"), "01:23");
  assert.ok(parseHumanSize("2.0 GB") > parseHumanSize("500 MB"));

  const cli = buildCliCommand(
    {
      url: "https://cdn.example.com/v.mp4",
      referer: "https://example.com/watch",
      cookies: "secret=1",
      token: "tok",
    },
    "/home/user/Downloads"
  );
  assert.match(cli, /^ariadm get "https:\/\/cdn\.example\.com\/v\.mp4"/);
  assert.match(cli, /--referer "https:\/\/example\.com\/watch"/);
  assert.match(cli, /-d "\/home\/user\/Downloads"/);
  assert.doesNotMatch(cli, /secret|tok/);

  assert.equal(validateDownloadUrl("https://example.com/a.zip").ok, true);
  assert.equal(validateDownloadUrl("magnet:?xt=urn:btih:123456").isMagnet, true);
  assert.equal(validateDownloadUrl("--exec=id").ok, false);
  assert.equal(validateDownloadUrl("file:///etc/passwd").ok, false);
  assert.equal(validateDownloadUrl("https://example.com/a b.zip").ok, false);
});

test("filter & sort tasks: status, category, search, buckets", () => {
  const tasks = [
    { id: "1", title: "Ubuntu ISO", url: "https://ex/u.iso", status: "downloading", kind: "disc", progress: 40, size: "2.0 GB", created_at: 10 },
    { id: "2", title: "Movie", url: "https://ex/m.m3u8", status: "completed", kind: "video", progress: 100, size: "500 MB", created_at: 30 },
    { id: "3", title: "Broken", url: "https://ex/b.zip", status: "error", kind: "archive", progress: 10, size: "10 MB", created_at: 20 },
  ];

  assert.equal(filterTasks(tasks, { status: "downloading" }).length, 1);
  assert.equal(filterTasks(tasks, { status: "completed", category: "video" }).length, 1);
  assert.equal(filterTasks(tasks, { query: "ubuntu" }).length, 1);
  assert.equal(filterTasks(tasks, { query: "m.m3u8" }).length, 1);

  const sortedByCreated = sortTasks(tasks, { key: "created_at", dir: "desc" });
  assert.deepEqual(sortedByCreated.map((t) => t.id), ["2", "3", "1"]);

  const sortedBySize = sortTasks(tasks, { key: "size", dir: "asc" });
  assert.deepEqual(sortedBySize.map((t) => t.id), ["3", "2", "1"]);

  const buckets = countTaskBuckets(tasks);
  assert.equal(buckets.all, 3);
  assert.equal(buckets.downloading, 1);
  assert.equal(buckets.completed, 1);
  assert.equal(buckets.error, 1);
  assert.equal(buckets.disc, 1);
});

test("api client: loopback validation, headers, error mapping", async () => {
  assert.equal(validateLoopbackBaseUrl("http://127.0.0.1:8899").ok, true);
  assert.equal(validateLoopbackBaseUrl("http://localhost:8899").ok, true);
  assert.equal(validateLoopbackBaseUrl("https://evil.com").ok, false);
  assert.equal(isDefaultDaemonUrl("http://127.0.0.1:8899"), true);
  assert.equal(isDefaultDaemonUrl("http://localhost:8899"), true);
  assert.equal(isDefaultDaemonUrl("http://127.0.0.1:9999"), false);
  assert.equal(isDefaultDaemonUrl("https://evil.example:8899"), false);
  assert.equal(buildEndpointUrl("http://127.0.0.1:8899/", "/api/tasks"), "http://127.0.0.1:8899/api/tasks");

  const hdrs = buildRequestHeaders("abc-token", true);
  assert.equal(hdrs["X-AriaDM-Token"], "abc-token");
  assert.equal(hdrs["Content-Type"], "application/json");

  const client = createApiClient({
    getConfig: () => ({ baseUrl: "http://127.0.0.1:8899", token: "secret" }),
    fetchImpl: async (url, opts) => {
      assert.equal(opts.headers["X-AriaDM-Token"], "secret");
      return new Response(JSON.stringify({ error: "unauthorized" }), { status: 401 });
    },
  });
  await assert.rejects(() => client.tasks(), (err) => err.status === 401 && err.code === "UNAUTHORIZED");

  const offlineClient = createApiClient({
    getConfig: () => ({ baseUrl: "http://127.0.0.1:8899", token: "" }),
    fetchImpl: async () => { throw new TypeError("fetch failed"); },
  });
  await assert.rejects(() => offlineClient.health(), (err) => err.code === "OFFLINE");
});

test("streams classification: segments filtered, master replaces variant, dedupe & playable", () => {
  assert.equal(isSegmentRequest("https://cdn.ex/seg-1.ts"), true);
  assert.equal(isSegmentRequest("https://cdn.ex/video.m4s"), true);
  assert.equal(isSegmentRequest("https://cdn.ex/frag/12"), true);
  assert.equal(isSegmentRequest("https://cdn.ex/video.mp4?range=0-100"), true);
  assert.equal(isSegmentRequest("https://cdn.ex/master.m3u8"), false);

  assert.equal(classifyResponse("https://cdn.ex/seg1.ts", []), null);
  assert.equal(classifyResponse("https://www.vlive.tv/video/123", []), null);
  assert.equal(classifyResponse("https://site.ex/manifest.json", [{ name: "content-type", value: "application/json" }]), null);
  const manifestApi = classifyResponse("https://cdn.ex/stream/manifest?id=42", [{ name: "content-type", value: "application/vnd.apple.mpegurl" }]);
  assert.equal(manifestApi.type, "HLS Stream");
  const vlManifest = classifyResponse("https://cdn.ex/video/manifest", []);
  assert.equal(vlManifest.type, "HLS Stream (.vl)");
  const hls = classifyResponse("https://cdn.ex/a/master.m3u8?tok=1", []);
  assert.equal(hls.type, "HLS Stream");
  assert.equal(hls.resolution, "--");

  // Variant arrives first, then master replaces it
  let state = upsertStreamList([], { url: "https://cdn.ex/v/720p.m3u8", type: "HLS Stream", title: "V" });
  assert.equal(state.list.length, 1);
  state = upsertStreamList(state.list, { url: "https://cdn.ex/v/master.m3u8", type: "HLS Stream", title: "M" });
  assert.equal(state.list.length, 1);
  assert.equal(state.list[0].url, "https://cdn.ex/v/master.m3u8");
  // Variant arriving after master is ignored
  state = upsertStreamList(state.list, { url: "https://cdn.ex/v/1080p.m3u8", type: "HLS Stream", title: "V2" });
  assert.equal(state.list.length, 1);

  // Dedupe by origin+pathname (ignoring query token)
  state = upsertStreamList([], { url: "https://cdn.ex/file.mp4?t=1", type: "MP4 Video", title: "A" });
  state = upsertStreamList(state.list, { url: "https://cdn.ex/file.mp4?t=2", type: "MP4 Video", title: "A" });
  assert.equal(state.list.length, 1);

  // Merge prefers real size/resolution
  const merged = mergeStreamLists(
    [{ url: "https://cdn.ex/a.mp4", type: "MP4 Video", title: "A", resolution: "--", size: "--", time: 100 }],
    [{ url: "https://cdn.ex/a.mp4", type: "MP4 Video", title: "A", resolution: "1080p", size: "50.0 MB", time: 200 }]
  );
  assert.equal(merged.length, 1);
  assert.equal(merged[0].resolution, "1080p");
  assert.equal(merged[0].size, "50.0 MB");

  assert.equal(isPlayableStream({ url: "https://cdn.ex/master.m3u8", type: "HLS Stream" }), true);
  assert.equal(isPlayableStream({ url: "https://cdn.ex/archive.zip", type: "Archive" }), false);
  assert.equal(isPlayableStream({ url: "magnet:?xt=urn:btih:abc", type: "Torrent" }), false);

  const vttSub = classifyResponse("https://cdn.ex/subs/vi.vtt", [{ name: "content-type", value: "text/vtt" }]);
  assert.equal(vttSub.category, "subtitle");
  assert.equal(vttSub.type, "Subtitle (VTT)");
  const ttSub = classifyResponse("https://www.youtube.com/api/timedtext?v=abc&lang=vi", []);
  assert.equal(ttSub.category, "subtitle");
  assert.equal(ttSub.lang, "vi");
  assert.equal(isSubtitleStream({ url: "https://cdn.ex/movie.srt", type: "Subtitle (SRT)", category: "subtitle" }), true);
  assert.equal(isPlayableStream({ url: "https://cdn.ex/movie.srt", type: "Subtitle (SRT)", category: "subtitle" }), false);
});
