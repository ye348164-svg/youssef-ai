package com.youssefai.app;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** HTTPS-only JSON client for the X AI server phone protocol. */
final class Api {
    private Api() {}

    static JSONObject post(String server, String path, JSONObject body, String token) throws Exception {
        HttpURLConnection conn = open(server, path, token);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        try (OutputStream out = conn.getOutputStream()) {
            out.write(body.toString().getBytes(StandardCharsets.UTF_8));
        }
        return read(conn);
    }

    /** Upload one recorded voice note for server transcription. */
    static JSONObject uploadAudio(String server, String path, File file,
                                  String contentType, String token) throws Exception {
        return uploadFile(server, path, file, contentType, token);
    }

    /** Upload one attachment (image, video or file) to the server. */
    static JSONObject uploadFile(String server, String path, File file,
                                 String contentType, String token) throws Exception {
        HttpURLConnection conn = open(server, path, token);
        String boundary = "----YoussefAi" + System.currentTimeMillis();
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
        try (OutputStream out = conn.getOutputStream()) {
            String head = "--" + boundary + "\r\n"
                    + "Content-Disposition: form-data; name=\"file\"; filename=\""
                    + file.getName() + "\"\r\n"
                    + "Content-Type: " + contentType + "\r\n\r\n";
            out.write(head.getBytes(StandardCharsets.UTF_8));
            try (FileInputStream in = new FileInputStream(file)) {
                byte[] buffer = new byte[8192];
                int read;
                while ((read = in.read(buffer)) > 0) out.write(buffer, 0, read);
            }
            out.write(("\r\n--" + boundary + "--\r\n").getBytes(StandardCharsets.UTF_8));
        }
        return read(conn);
    }

    static JSONObject delete(String server, String path, String token) throws Exception {
        HttpURLConnection conn = open(server, path, token);
        conn.setRequestMethod("DELETE");
        return read(conn);
    }

    static JSONObject get(String server, String path, String token) throws Exception {
        HttpURLConnection conn = open(server, path, token);
        conn.setRequestMethod("GET");
        return read(conn);
    }

    static JSONArray getArray(String server, String path, String token) throws Exception {
        HttpURLConnection conn = open(server, path, token);
        conn.setRequestMethod("GET");
        int status = conn.getResponseCode();
        InputStream stream = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
        StringBuilder text = new StringBuilder();
        if (stream != null) {
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(stream, StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) text.append(line);
            }
        }
        if (status >= 400) {
            String detail = "السيرفر رد بخطأ " + status;
            try { detail = new JSONObject(text.toString()).optString("detail", detail); }
            catch (Exception ignored) {}
            throw new IllegalStateException(detail);
        }
        return text.length() == 0 ? new JSONArray() : new JSONArray(text.toString());
    }

    private static HttpURLConnection open(String server, String path, String token) throws Exception {
        String base = server.trim();
        while (base.endsWith("/")) base = base.substring(0, base.length() - 1);
        if (!base.startsWith("https://")) {
            throw new IllegalArgumentException("رابط السيرفر لازم يبدأ بـ https://");
        }
        HttpURLConnection conn = (HttpURLConnection) new URL(base + path).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(90000); // chat + server wake-up can be slow
        conn.setRequestProperty("Accept", "application/json");
        if (token != null && token.startsWith("Bearer ")) {
            conn.setRequestProperty("Authorization", token);
        } else if (token != null && !token.isEmpty()) {
            conn.setRequestProperty("x-device-token", token);
        }
        return conn;
    }

    private static JSONObject read(HttpURLConnection conn) throws Exception {
        int status = conn.getResponseCode();
        InputStream stream = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
        StringBuilder text = new StringBuilder();
        if (stream != null) {
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(stream, StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) text.append(line);
            }
        }
        JSONObject json = text.length() == 0 ? new JSONObject() : new JSONObject(text.toString());
        if (status >= 400) {
            throw new IllegalStateException(json.optString("detail",
                    "السيرفر رد بخطأ " + status));
        }
        return json;
    }
}
