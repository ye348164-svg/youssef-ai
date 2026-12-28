package com.youssefai.app;

import android.graphics.Color;
import android.graphics.Typeface;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.TextPaint;
import android.text.style.BackgroundColorSpan;
import android.text.style.ClickableSpan;
import android.text.style.ForegroundColorSpan;
import android.text.style.QuoteSpan;
import android.text.style.RelativeSizeSpan;
import android.text.style.StrikethroughSpan;
import android.text.style.StyleSpan;
import android.text.style.TypefaceSpan;
import android.os.Build;
import android.text.style.URLSpan;
import android.view.View;

import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Small, allocation-light Markdown renderer for chat bubbles.
 *
 * Supports what model replies actually contain: headings, bold,
 * italic, strikethrough, inline code, fenced code blocks (with a
 * language label line), bullet/numbered lists, blockquotes, links,
 * bare URLs and simple tables (kept monospace so columns survive).
 * No external library, bounded input, and plain text stays plain —
 * a 20k reply is truncated for rendering, never for copying (the
 * caller keeps the original string for copy/listen).
 */
final class Markdown {
    private Markdown() {}

    interface LinkHandler { void open(String url); }

    static final int MAX_RENDER_CHARS = 24000;

    private static final Pattern LINK =
            Pattern.compile("\\[([^\\]]{1,200})\\]\\((https?://[^)\\s]+)\\)");
    private static final Pattern BARE_URL =
            Pattern.compile("(https?://[^\\s<>\"']+|www\\.[^\\s<>\"']+)");
    // Compiled once: render() runs on every streaming paint, and
    // Pattern.compile per line per paint is pure jank.
    private static final Pattern BULLET =
            Pattern.compile("^(\\s*)[-*+]\\s+(.*)$");
    private static final Pattern NUMBERED =
            Pattern.compile("^(\\s*)(\\d{1,3})[.)]\\s+(.*)$");
    private static final Pattern HR =
            Pattern.compile("(-{3,}|\\*{3,}|_{3,})");
    private static final Pattern TABLE_SEP =
            Pattern.compile("\\|[\\s:|-]+\\|");
    // Nested inline markup recursion cap: a crafted reply with
    // thousands of nested ** markers must not stack-overflow.
    private static final int MAX_INLINE_DEPTH = 8;

    static CharSequence render(String raw, int textColor, int codeBg,
                               int accent, LinkHandler links) {
        String value = raw == null ? "" : raw;
        if (value.length() > MAX_RENDER_CHARS) {
            value = value.substring(0, MAX_RENDER_CHARS)
                    + "\n\n… (الرد طويل، انسخه عشان تشوفه كامل)";
        }
        SpannableStringBuilder out = new SpannableStringBuilder();
        String[] lines = value.split("\n", -1);
        boolean inCode = false;
        String codeLang = "";
        for (int i = 0; i < lines.length; i++) {
            String line = lines[i];
            String trimmed = line.trim();
            if (trimmed.startsWith("```")) {
                if (!inCode) {
                    inCode = true;
                    codeLang = trimmed.substring(3).trim();
                    if (out.length() > 0) out.append("\n");
                    int start = out.length();
                    out.append(codeLang.isEmpty() ? "كود" : codeLang)
                            .append("\n");
                    out.setSpan(new ForegroundColorSpan(accent), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    out.setSpan(new StyleSpan(Typeface.BOLD), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                } else {
                    inCode = false;
                    codeLang = "";
                }
                continue;
            }
            if (inCode) {
                int start = out.length();
                out.append(line).append("\n");
                out.setSpan(new TypefaceSpan("monospace"), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new BackgroundColorSpan(codeBg), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new RelativeSizeSpan(0.92f), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                continue;
            }
            if (i > 0 && out.length() > 0
                    && out.charAt(out.length() - 1) != '\n') {
                out.append("\n");
            }
            if (trimmed.isEmpty()) {
                if (out.length() > 0
                        && out.charAt(out.length() - 1) != '\n') {
                    out.append("\n");
                }
                continue;
            }
            // Headings
            int hashes = 0;
            while (hashes < trimmed.length()
                    && trimmed.charAt(hashes) == '#') hashes++;
            if (hashes >= 1 && hashes <= 4 && trimmed.length() > hashes
                    && trimmed.charAt(hashes) == ' ') {
                int start = out.length();
                appendInline(out, trimmed.substring(hashes + 1),
                        accent, codeBg, links);
                out.setSpan(new StyleSpan(Typeface.BOLD), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new RelativeSizeSpan(
                        hashes == 1 ? 1.35f : hashes == 2 ? 1.22f : 1.1f),
                        start, out.length(),
                        Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                continue;
            }
            // Horizontal rule
            if (HR.matcher(trimmed).matches()) {
                int start = out.length();
                out.append("─ ─ ─ ─ ─ ─ ─ ─");
                out.setSpan(new ForegroundColorSpan(accent), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                continue;
            }
            // Table rows stay monospace; the separator row is dropped.
            if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
                if (TABLE_SEP.matcher(trimmed).matches()) continue;
                int start = out.length();
                out.append(trimmed.replace("|", " │ "));
                out.setSpan(new TypefaceSpan("monospace"), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new RelativeSizeSpan(0.9f), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                continue;
            }
            // Blockquote
            if (trimmed.startsWith(">")) {
                int start = out.length();
                appendInline(out, trimmed.replaceFirst("^>\\s?", ""),
                        accent, codeBg, links);
                // QuoteSpan(int) is API 28+; minSdk is 26, where it
            // would crash rendering any blockquote.
            out.setSpan(Build.VERSION.SDK_INT >= 28
                            ? new QuoteSpan(accent) : new QuoteSpan(),
                    start, out.length(),
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new StyleSpan(Typeface.ITALIC), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                continue;
            }
            // Lists: keep a clear marker, indent nested items a little.
            Matcher bullet = BULLET.matcher(line);
            Matcher numbered = NUMBERED.matcher(line);
            if (bullet.matches()) {
                int indent = Math.min(3, bullet.group(1).length() / 2);
                for (int k = 0; k < indent; k++) out.append("    ");
                int start = out.length();
                out.append("•  ");
                out.setSpan(new ForegroundColorSpan(accent), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                appendInline(out, bullet.group(2), accent, codeBg, links);
                continue;
            }
            if (numbered.matches()) {
                int indent = Math.min(3, numbered.group(1).length() / 2);
                for (int k = 0; k < indent; k++) out.append("    ");
                int start = out.length();
                out.append(numbered.group(2)).append(".  ");
                out.setSpan(new ForegroundColorSpan(accent), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                out.setSpan(new StyleSpan(Typeface.BOLD), start,
                        out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                appendInline(out, numbered.group(3), accent, codeBg, links);
                continue;
            }
            appendInline(out, line, accent, codeBg, links);
        }
        // Trim trailing blank lines the block handling may have added.
        int end = out.length();
        while (end > 0 && out.charAt(end - 1) == '\n') end--;
        return end == out.length() ? out : out.subSequence(0, end);
    }

    /** Inline: `code`, **bold**, *italic*, ~~strike~~, [text](url), URLs. */
    private static void appendInline(SpannableStringBuilder out,
                                     String text, int accent, int codeBg,
                                     LinkHandler links) {
        appendInline(out, text, accent, codeBg, links, 0);
    }

    private static void appendInline(SpannableStringBuilder out,
                                     String text, int accent, int codeBg,
                                     LinkHandler links, int depth) {
        if (depth > MAX_INLINE_DEPTH) {
            out.append(text);
            return;
        }
        int i = 0;
        while (i < text.length()) {
            char c = text.charAt(i);
            // Inline code first: its content is literal.
            if (c == '`') {
                int close = text.indexOf('`', i + 1);
                if (close > i + 1) {
                    int start = out.length();
                    out.append(text, i + 1, close);
                    out.setSpan(new TypefaceSpan("monospace"), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    out.setSpan(new BackgroundColorSpan(codeBg), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    i = close + 1;
                    continue;
                }
            }
            if (text.startsWith("**", i) || text.startsWith("__", i)) {
                String marker = text.substring(i, i + 2);
                int close = text.indexOf(marker, i + 2);
                if (close > i + 2) {
                    int start = out.length();
                    appendInline(out, text.substring(i + 2, close),
                            accent, codeBg, links, depth + 1);
                    out.setSpan(new StyleSpan(Typeface.BOLD), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    i = close + 2;
                    continue;
                }
            }
            if (text.startsWith("~~", i)) {
                int close = text.indexOf("~~", i + 2);
                if (close > i + 2) {
                    int start = out.length();
                    appendInline(out, text.substring(i + 2, close),
                            accent, codeBg, links, depth + 1);
                    out.setSpan(new StrikethroughSpan(), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    i = close + 2;
                    continue;
                }
            }
            if (c == '*' || c == '_') {
                int close = text.indexOf(c, i + 1);
                if (close > i + 1 && close - i < 200) {
                    int start = out.length();
                    appendInline(out, text.substring(i + 1, close),
                            accent, codeBg, links, depth + 1);
                    out.setSpan(new StyleSpan(Typeface.ITALIC), start,
                            out.length(), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                    i = close + 1;
                    continue;
                }
            }
            if (c == '[') {
                // Region match, not substring(i): copying the rest
                // of the line per '['/'h' made long lines O(n^2)
                // on every streaming paint.
                Matcher m = LINK.matcher(text);
                m.region(i, text.length());
                if (m.lookingAt()) {
                    int start = out.length();
                    out.append(m.group(1));
                    addLinkSpan(out, start, out.length(), m.group(2),
                            accent, links);
                    i = m.end();
                    continue;
                }
            }
            if ((c == 'h' || c == 'w')
                    && (i == 0 || Character.isWhitespace(text.charAt(i - 1)))) {
                Matcher m = BARE_URL.matcher(text);
                m.region(i, text.length());
                if (m.lookingAt()) {
                    String raw = m.group();
                    String trimmed = raw.replaceAll("[).,،؛!?]+$", "");
                    if (!trimmed.isEmpty()) {
                        String url = trimmed.toLowerCase(Locale.ROOT)
                                .startsWith("www.")
                                ? "https://" + trimmed : trimmed;
                        int start = out.length();
                        out.append(trimmed);
                        addLinkSpan(out, start, out.length(), url,
                                accent, links);
                        i += trimmed.length();
                        continue;
                    }
                }
            }
            out.append(c);
            i++;
        }
    }

    private static void addLinkSpan(SpannableStringBuilder out, int start,
                                    int end, String url, int accent,
                                    LinkHandler links) {
        if (links == null) {
            out.setSpan(new URLSpan(url), start, end,
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            return;
        }
        out.setSpan(new ClickableSpan() {
            @Override public void onClick(View widget) { links.open(url); }
            @Override public void updateDrawState(TextPaint ds) {
                ds.setColor(accent);
                ds.setUnderlineText(true);
            }
        }, start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
    }

    /** Extract the first fenced code block, for a "copy code" action. */
    static String firstCodeBlock(String raw) {
        if (raw == null) return "";
        int open = raw.indexOf("```");
        if (open < 0) return "";
        int lineEnd = raw.indexOf('\n', open);
        if (lineEnd < 0) return "";
        int close = raw.indexOf("```", lineEnd);
        if (close < 0) return raw.substring(lineEnd + 1).trim();
        return raw.substring(lineEnd + 1, close).trim();
    }

    static boolean hasCodeBlock(String raw) {
        return raw != null && raw.contains("```");
    }

    /** Dark/light code background that keeps monospace readable. */
    static int codeBackground(boolean lightTheme) {
        return lightTheme ? Color.rgb(226, 232, 240)
                : Color.rgb(10, 26, 56);
    }
}
