package com.youssefai.app;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URLEncoder;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.Map;
import java.util.zip.GZIPInputStream;

/**
 * HTTPS-only JSON client for the X AI server phone protocol.
 *
 * Hardening (7.2): the endpoint is validated (https, real host, no
 * embedded credentials/query/fragment), every request has connect/read
 * timeouts, responses are size-capped while streaming, uploads are
 * size/type checked before a byte is sent, and idempotent GETs retry
 * once only when the connection itself failed before the request was
 * sent — a read failure after the server may have processed the GET
 * is never replayed.
 */
final class Api {
    private Api() {}

    static final long MAX_ATTACHMENT_BYTES = 25L * 1024 * 1024;
    static final long MAX_AUDIO_BYTES = 15L * 1024 * 1024;
    static final long MAX_VOICE_SAMPLE_BYTES = 10L * 1024 * 1024;
    private static final int MAX_JSON_RESPONSE_BYTES = 8 * 1024 * 1024;
    private static final int MAX_JSON_REQUEST_BYTES = 1024 * 1024;
    // Weak-network friendly: fail a dead connection fast enough to
    // show the offline queue, but give real generation/upload time.
    private static final int CONNECT_TIMEOUT_MS = 9000;
    private static final int GET_READ_TIMEOUT_MS = 25000;
    private static final int POST_READ_TIMEOUT_MS = 90000;
    private static final int UPLOAD_READ_TIMEOUT_MS = 150000;
    private static final int VOICE_READ_TIMEOUT_MS = 40000;

    /** Server/HTTP failure with the status kept for the caller, so a
     *  401 (session ended) is never confused with being offline. */
    static final class ApiException extends IllegalStateException {
        final int status;
        ApiException(int status, String message) {
            super(message);
            this.status = status;
        }
        boolean isAuthFailure() { return status == 401 || status == 403; }
    }

    interface UploadProgress { void onProgress(long sent, long total); }

    // ------------------------------------------------------------ endpoint
    /** Normalize + validate a server endpoint, or throw in Arabic. */
    static String validateServer(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) {
            throw new IllegalArgumentException(
                    "لسه مفيش رابط سيرفر. اكتب رابط HTTPS في إعدادات السيرفر.");
        }
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c <= ' ' || c == '"' || c == '\'' || c == '<' || c == '>') {
                throw new IllegalArgumentException("رابط السيرفر فيه حروف مش مسموحة");
            }
        }
        URI uri;
        try {
            uri = new URI(value);
        } catch (Exception e) {
            throw new IllegalArgumentException("رابط السيرفر مش مظبوط");
        }
        if (!"https".equalsIgnoreCase(uri.getScheme() == null ? "" : uri.getScheme())) {
            throw new IllegalArgumentException("رابط السيرفر لازم يبدأ بـ https://");
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty() || !host.contains(".")) {
            throw new IllegalArgumentException("رابط السيرفر لازم يكون فيه اسم موقع صحيح");
        }
        if (uri.getUserInfo() != null) {
            throw new IllegalArgumentException(
                    "رابط السيرفر ماينفعش يكون فيه اسم مستخدم أو كلمة سر");
        }
        if (uri.getQuery() != null || uri.getFragment() != null) {
            throw new IllegalArgumentException(
                    "رابط السيرفر ماينفعش يكون فيه علامة استفهام أو #");
        }
        int port = uri.getPort();
        if (port != -1 && (port < 1 || port > 65535)) {
            throw new IllegalArgumentException("منفذ السيرفر مش صحيح");
        }
        String path = uri.getPath() == null ? "" : uri.getPath();
        while (path.endsWith("/")) path = path.substring(0, path.length() - 1);
        StringBuilder out = new StringBuilder("https://")
                .append(host.toLowerCase(Locale.US));
        if (port != -1 && port != 443) out.append(':').append(port);
        out.append(path);
        return out.toString();
    }

    static boolean isValidServer(String raw) {
        try {
            validateServer(raw);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    static String queryEncode(String value) {
        try {
            return URLEncoder.encode(value == null ? "" : value, "UTF-8");
        } catch (Exception e) {
            return "";
        }
    }

    // ------------------------------------------------------------ requests
    static JSONObject post(String server, String path, JSONObject body,
                           String token) throws Exception {
        byte[] payload = (body == null ? new JSONObject() : body)
                .toString().getBytes(StandardCharsets.UTF_8);
        if (payload.length > MAX_JSON_REQUEST_BYTES) {
            throw new IllegalArgumentException("الطلب أكبر من الحد المسموح");
        }
        HttpURLConnection conn = open(server, path, token,
                POST_READ_TIMEOUT_MS);
        try {
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setFixedLengthStreamingMode(payload.length);
            conn.setRequestProperty("Content-Type",
                    "application/json; charset=utf-8");
            try (OutputStream out = conn.getOutputStream()) {
                out.write(payload);
            }
            return readJson(conn);
        } finally {
            conn.disconnect();
        }
    }

    /** POST JSON, return capped raw bytes (server voice MP3). */
    static byte[] postBytes(String server, String path, JSONObject body,
                            String token, String accept,
                            int maxResponseBytes) throws Exception {
        byte[] payload = (body == null ? new JSONObject() : body)
                .toString().getBytes(StandardCharsets.UTF_8);
        if (payload.length > MAX_JSON_REQUEST_BYTES) {
            throw new IllegalArgumentException("الطلب أكبر من الحد المسموح");
        }
        HttpURLConnection conn = open(server, path, token,
                VOICE_READ_TIMEOUT_MS);
        try {
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setFixedLengthStreamingMode(payload.length);
            conn.setRequestProperty("Content-Type",
                    "application/json; charset=utf-8");
            if (accept != null && !accept.isEmpty()) {
                conn.setRequestProperty("Accept", accept);
            }
            try (OutputStream out = conn.getOutputStream()) {
                out.write(payload);
            }
            int status = conn.getResponseCode();
            byte[] bytes = readCapped(conn, status, maxResponseBytes);
            if (status >= 400) throw errorFrom(status, bytes);
            return bytes;
        } finally {
            conn.disconnect();
        }
    }

    static JSONObject delete(String server, String path, String token)
            throws Exception {
        HttpURLConnection conn = open(server, path, token,
                GET_READ_TIMEOUT_MS);
        try {
            conn.setRequestMethod("DELETE");
            return readJson(conn);
        } finally {
            conn.disconnect();
        }
    }

    static JSONObject get(String server, String path, String token)
            throws Exception {
        HttpURLConnection conn = connectGet(server, path, token);
        try {
            return readJson(conn);
        } finally {
            conn.disconnect();
        }
    }

    static JSONArray getArray(String server, String path, String token)
            throws Exception {
        HttpURLConnection conn = connectGet(server, path, token);
        try {
            int status = conn.getResponseCode();
            byte[] bytes = readCapped(conn, status, MAX_JSON_RESPONSE_BYTES);
            if (status >= 400) throw errorFrom(status, bytes);
            String text = new String(bytes, StandardCharsets.UTF_8).trim();
            return text.isEmpty() ? new JSONArray() : new JSONArray(text);
        } finally {
            conn.disconnect();
        }
    }

    /**
     * Open a GET and establish the connection. Only a failure during
     * connect (DNS/TLS/TCP, before any request bytes are sent) is
     * retried once; anything after that is reported, never replayed.
     */
    private static HttpURLConnection connectGet(String server, String path,
                                                String token) throws Exception {
        IOException last = null;
        for (int attempt = 0; attempt < 2; attempt++) {
            HttpURLConnection conn = open(server, path, token,
                    GET_READ_TIMEOUT_MS);
            conn.setRequestMethod("GET");
            try {
                conn.connect();
                return conn;
            } catch (IOException e) {
                last = e;
                conn.disconnect();
                if (attempt == 0) Thread.sleep(450);
            }
        }
        throw last == null ? new IOException("معرفناش نوصل للسيرفر") : last;
    }

    // -------------------------------------------------------------- upload
    /** Upload one recorded voice note for server transcription. */
    static JSONObject uploadAudio(String server, String path, File file,
                                  String contentType, String token)
            throws Exception {
        String type = normalizeType(contentType);
        if (!type.startsWith("audio/")) {
            throw new IllegalArgumentException("الريكورد لازم يكون ملف صوت");
        }
        return uploadMultipart(server, path, file, type, token, null,
                MAX_AUDIO_BYTES, null);
    }

    /** Upload one attachment (image, video, audio or document). */
    static JSONObject uploadFile(String server, String path, File file,
                                 String contentType, String token)
            throws Exception {
        return uploadFile(server, path, file, contentType, token, null);
    }

    static JSONObject uploadFile(String server, String path, File file,
                                 String contentType, String token,
                                 UploadProgress progress) throws Exception {
        String type = normalizeType(contentType);
        if (!isAllowedAttachmentType(type, file == null ? "" : file.getName())) {
            throw new IllegalArgumentException(
                    "نوع الملف ده مش مدعوم. اختار صورة أو فيديو أو صوت "
                            + "أو PDF أو ملف نصي أو مستند أو ZIP.");
        }
        return uploadMultipart(server, path, file, type, token, null,
                MAX_ATTACHMENT_BYTES, progress);
    }

    /** Multipart upload with extra text fields (voice sample consent). */
    static JSONObject uploadMultipart(String server, String path, File file,
                                      String contentType, String token,
                                      Map<String, String> fields,
                                      long maxBytes) throws Exception {
        return uploadMultipart(server, path, file, contentType, token,
                fields, maxBytes, null);
    }

    static JSONObject uploadMultipart(String server, String path, File file,
                                      String contentType, String token,
                                      Map<String, String> fields,
                                      long maxBytes,
                                      UploadProgress progress)
            throws Exception {
        if (file == null || !file.isFile()) {
            throw new IllegalArgumentException("الملف مش موجود على التليفون");
        }
        long size = file.length();
        if (size <= 0) {
            throw new IllegalArgumentException("الملف فاضي");
        }
        if (size > maxBytes) {
            throw new IllegalArgumentException("الملف أكبر من الحد المسموح ("
                    + (maxBytes / (1024 * 1024)) + "MB)");
        }
        String type = normalizeType(contentType);
        if (!type.matches("[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+")) {
            throw new IllegalArgumentException("نوع الملف مش معروف");
        }
        String boundary = "----XAiUpload" + System.nanoTime();
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        if (fields != null) {
            for (Map.Entry<String, String> field : fields.entrySet()) {
                String name = field.getKey() == null ? ""
                        : field.getKey().replaceAll("[^A-Za-z0-9_-]", "");
                if (name.isEmpty()) continue;
                String value = field.getValue() == null ? "" : field.getValue();
                head.write(("--" + boundary + "\r\n"
                        + "Content-Disposition: form-data; name=\"" + name
                        + "\"\r\n\r\n" + value + "\r\n")
                        .getBytes(StandardCharsets.UTF_8));
            }
        }
        head.write(("--" + boundary + "\r\n"
                + "Content-Disposition: form-data; name=\"file\"; filename=\""
                + safeFileName(file.getName()) + "\"\r\n"
                + "Content-Type: " + type + "\r\n\r\n")
                .getBytes(StandardCharsets.UTF_8));
        byte[] tail = ("\r\n--" + boundary + "--\r\n")
                .getBytes(StandardCharsets.UTF_8);
        HttpURLConnection conn = open(server, path, token,
                UPLOAD_READ_TIMEOUT_MS);
        try {
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setFixedLengthStreamingMode(
                    head.size() + size + tail.length);
            conn.setRequestProperty("Content-Type",
                    "multipart/form-data; boundary=" + boundary);
            long totalBytes = head.size() + size + tail.length;
            try (OutputStream out = conn.getOutputStream()) {
                out.write(head.toByteArray());
                long sent = head.size();
                if (progress != null) progress.onProgress(sent, totalBytes);
                try (FileInputStream in = new FileInputStream(file)) {
                    byte[] buffer = new byte[65536];
                    int read;
                    long fileSent = 0;
                    long lastReport = 0;
                    while ((read = in.read(buffer)) > 0) {
                        fileSent += read;
                        if (fileSent > maxBytes) {
                            throw new IllegalArgumentException(
                                    "الملف كبر عن الحد المسموح أثناء الرفع");
                        }
                        out.write(buffer, 0, read);
                        sent += read;
                        // At most ~10 UI updates/sec on a slow uplink.
                        long now = System.currentTimeMillis();
                        if (progress != null
                                && (now - lastReport >= 120
                                        || fileSent == size)) {
                            lastReport = now;
                            progress.onProgress(sent, totalBytes);
                        }
                    }
                }
                out.write(tail);
                if (progress != null) {
                    progress.onProgress(totalBytes, totalBytes);
                }
            }
            return readJson(conn);
        } finally {
            conn.disconnect();
        }
    }

    private static String normalizeType(String contentType) {
        String type = contentType == null ? "" : contentType.trim()
                .toLowerCase(Locale.US);
        int semi = type.indexOf(';');
        if (semi >= 0) type = type.substring(0, semi).trim();
        return type;
    }

    private static boolean isAllowedAttachmentType(String type, String name) {
        if (type.startsWith("image/") || type.startsWith("video/")
                || type.startsWith("audio/") || type.startsWith("text/")) {
            return !"text/html".equals(type);
        }
        switch (type) {
            case "application/pdf":
            case "application/msword":
            case "application/vnd.ms-excel":
            case "application/vnd.ms-powerpoint":
            case "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            case "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            case "application/vnd.openxmlformats-officedocument.presentationml.presentation":
            case "application/zip":
            case "application/x-zip-compressed":
            case "application/json":
                return true;
            case "application/octet-stream":
                // Some pickers report no type; trust only known document
                // extensions then, never executables or scripts.
                String lower = name == null ? ""
                        : name.toLowerCase(Locale.US);
                return lower.matches(".*\\.(pdf|doc|docx|xls|xlsx|ppt|pptx|"
                        + "zip|txt|md|csv|json|jpg|jpeg|png|gif|webp|"
                        + "mp4|mov|mp3|m4a|wav|ogg)$");
            default:
                return false;
        }
    }

    private static String safeFileName(String name) {
        String safe = name == null ? "file"
                : name.replaceAll("[\\\\/\"\\r\\n]", "_").trim();
        if (safe.isEmpty()) safe = "file";
        return safe.length() > 120 ? safe.substring(safe.length() - 120) : safe;
    }

    // -------------------------------------------------------------- internals
    private static HttpURLConnection open(String server, String path,
                                          String token, int readTimeoutMs)
            throws Exception {
        String base = validateServer(server);
        String suffix = path == null ? "" : path;
        if (!suffix.startsWith("/")) suffix = "/" + suffix;
        HttpURLConnection conn = (HttpURLConnection)
                new URL(base + suffix).openConnection();
        conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
        conn.setReadTimeout(readTimeoutMs);
        conn.setUseCaches(false);
        conn.setInstanceFollowRedirects(false);
        conn.setRequestProperty("Accept", "application/json");
        conn.setRequestProperty("Accept-Encoding", "gzip");
        conn.setRequestProperty("User-Agent", "X-AI-Android/7.2");
        conn.setRequestProperty("Connection", "keep-alive");
        if (token != null && token.startsWith("Bearer ")) {
            conn.setRequestProperty("Authorization", token);
        } else if (token != null && !token.isEmpty()) {
            conn.setRequestProperty("x-device-token", token);
        }
        return conn;
    }

    private static JSONObject readJson(HttpURLConnection conn) throws Exception {
        int status = conn.getResponseCode();
        byte[] bytes = readCapped(conn, status, MAX_JSON_RESPONSE_BYTES);
        if (status >= 400) throw errorFrom(status, bytes);
        String text = new String(bytes, StandardCharsets.UTF_8).trim();
        return text.isEmpty() ? new JSONObject() : new JSONObject(text);
    }

    /** Stream a response with a hard cap; never buffer unbounded data. */
    private static byte[] readCapped(HttpURLConnection conn, int status,
                                     int maxBytes) throws Exception {
        InputStream stream = status >= 400
                ? conn.getErrorStream() : conn.getInputStream();
        if (stream == null) return new byte[0];
        String encoding = conn.getContentEncoding();
        boolean gzipped = encoding != null
                && encoding.toLowerCase(Locale.US).contains("gzip");
        long declared = conn.getContentLengthLong();
        if (!gzipped && declared > maxBytes) {
            stream.close();
            throw new IllegalStateException(
                    "رد السيرفر أكبر من الحد المسموح على التليفون");
        }
        InputStream decoded = gzipped ? new GZIPInputStream(stream) : stream;
        try (InputStream in = decoded;
             ByteArrayOutputStream out = new ByteArrayOutputStream(
                     (int) Math.min(maxBytes, 65536))) {
            byte[] buffer = new byte[32768];
            int read;
            int total = 0;
            while ((read = in.read(buffer)) > 0) {
                total += read;
                if (total > maxBytes) {
                    throw new IllegalStateException(
                            "رد السيرفر أكبر من الحد المسموح على التليفون");
                }
                out.write(buffer, 0, read);
            }
            return out.toByteArray();
        }
    }

    private static ApiException errorFrom(int status, byte[] bytes) {
        String detail = "السيرفر رد بخطأ " + status;
        try {
            JSONObject json = new JSONObject(
                    new String(bytes, StandardCharsets.UTF_8));
            String fromServer = json.optString("detail", "");
            if (!fromServer.isEmpty()) detail = fromServer;
        } catch (Exception ignored) {}
        if (status == 401 || status == 403) {
            detail = detail + " (صلاحية/تسجيل دخول)";
        } else if (status == 413) {
            detail = "الحجم أكبر من اللي السيرفر بيقبله: " + detail;
        } else if (status == 429) {
            detail = "طلبات كتير بسرعة، استنى شوية وحاول تاني.";
        } else if (status >= 500) {
            detail = "السيرفر تعبان لحظة (" + status
                    + ")، استنى ثواني وحاول تاني.";
        }
        return new ApiException(status, detail);
    }
}
