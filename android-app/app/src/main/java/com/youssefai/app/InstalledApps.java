package com.youssefai.app;

import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Resolves a spoken/typed app name to any launchable app installed on this
 * phone. Matching is deliberately forgiving: Arabic or English, with or
 * without «ال», common transliterations («تيكتوك» -> TikTok), partial names
 * and small spelling differences. It never invents a package: only apps
 * Android reports as launchable on this device can be returned.
 */
final class InstalledApps {
    static final class Match {
        final String packageName;
        final String label;
        final int score;
        Match(String packageName, String label, int score) {
            this.packageName = packageName;
            this.label = label;
            this.score = score;
        }
    }

    private static final Map<String, String[]> ALIASES = new HashMap<>();
    static {
        alias("TikTok", "تيكتوك", "تيك توك", "التيكتوك");
        alias("WhatsApp", "واتساب", "واتس اب", "واتس", "الواتساب");
        alias("YouTube", "يوتيوب", "اليوتيوب");
        alias("Instagram", "انستجرام", "انستغرام", "انستا", "الانستجرام");
        alias("Facebook", "فيسبوك", "فيس بوك", "فيس");
        alias("Messenger", "ماسنجر", "الماسنجر");
        alias("Telegram", "تليجرام", "تيليجرام", "التليجرام");
        alias("eFootball", "اي فوتبول", "ايفوتبول", "بيس", "e football");
        alias("FC Mobile", "اف سي موبايل", "فيفا موبايل", "fifa mobile");
        alias("Chrome", "كروم", "جوجل كروم", "google chrome");
        alias("Gmail", "جيميل", "جميل", "البريد");
        alias("Maps", "خرايط", "خرائط", "خرايط جوجل", "google maps");
        alias("Google Play", "متجر بلاي", "بلاي ستور", "play store",
                "جوجل بلاي", "المتجر");
        alias("Drive", "درايف", "جوجل درايف", "google drive");
        alias("Docs", "مستندات", "جوجل مستندات", "google docs");
        alias("Translate", "ترجمه", "مترجم", "جوجل ترجمه", "google translate");
        alias("Camera", "كاميرا", "الكاميرا");
        alias("Gallery", "معرض", "المعرض", "صور", "الصور");
        alias("Photos", "صور جوجل", "google photos");
        alias("Clock", "ساعه", "الساعه", "منبه", "المنبه");
        alias("Calculator", "حاسبه", "الحاسبه", "اله حاسبه");
        alias("Calendar", "تقويم", "التقويم", "نتيجه");
        alias("Contacts", "جهات الاتصال", "الاسماء", "الأسماء");
        alias("Phone", "الهاتف", "المكالمات", "التليفون", "الاتصال");
        alias("Messages", "الرسايل", "الرسائل", "مسدجات");
        alias("Files", "الملفات", "ملفاتي", "مدير الملفات");
        alias("Settings", "اعدادات", "الإعدادات", "اعدادات التليفون");
        alias("Notes", "ملاحظات", "الملاحظات", "النوتس");
        alias("Weather", "الطقس", "الجو");
        alias("Wallet", "المحفظه", "محفظه جوجل", "google wallet");
        alias("Spotify", "سبوتيفاي");
        alias("Netflix", "نتفليكس");
        alias("X", "تويتر", "اكس", "twitter");
        alias("Snapchat", "سناب شات", "سناب");
        alias("CapCut", "كاب كات", "كابكت");
        alias("Roblox", "روبلوكس");
        alias("PUBG", "ببجي", "pubg mobile");
        alias("Free Fire", "فري فاير");
        alias("Minecraft", "ماين كرافت");
        alias("Candy Crush", "كاندي كراش");
        alias("Subway Surfers", "صب واي", "ساب واي");
        alias("Temple Run", "تمبل ران");
        alias("ChatGPT", "شات جي بي تي", "تشات جي بي تي", "chat gpt");
        alias("Gemini", "جيمناي", "جيميناي", "جمناي");
        alias("Claude", "كلود");
        alias("Copilot", "كوبايلوت", "كو بايلوت");
        alias("Pinterest", "بينترست", "بنترست");
        alias("LinkedIn", "لينكد ان", "لينكدإن");
        alias("Reddit", "ريديت");
        alias("Discord", "ديسكورد");
        alias("SoundCloud", "ساوند كلاود", "ساوندكلاود");
        alias("Anghami", "انغامي", "أنغامي");
        alias("Deezer", "ديزر");
        alias("Shahid", "شاهد");
        alias("Watch It", "واتش ات", "واتش إت");
        alias("Amazon", "امازون", "أمازون");
        alias("Noon", "نون");
        alias("Jumia", "جوميا");
        alias("Talabat", "طلبات");
        alias("Uber", "اوبر", "أوبر");
        alias("Careem", "كريم");
        alias("InstaPay", "انستاباي", "انستا باي");
        alias("Fawry", "فوري");
        alias("Vodafone", "فودافون");
        alias("Orange", "اورانج", "أورانج");
        alias("WE", "وي", "المصريه للاتصالات");
    }

    private static void alias(String canonical, String... spoken) {
        ALIASES.put(normalize(canonical), new String[]{canonical});
        for (String value : spoken) {
            String key = normalize(value);
            String[] old = ALIASES.get(key);
            if (old == null) {
                ALIASES.put(key, new String[]{canonical});
            } else {
                String[] next = new String[old.length + 1];
                System.arraycopy(old, 0, next, 0, old.length);
                next[old.length] = canonical;
                ALIASES.put(key, next);
            }
        }
    }

    private InstalledApps() {}

    // Querying every launcher activity + loading every label is the
    // slowest part of "افتح تيك توك" on a mid-range phone. Cache the
    // launchable list (package + label) for a few minutes; a newly
    // installed app appears after the TTL or a process restart.
    private static final long CACHE_TTL_MS = 5 * 60 * 1000L;
    private static volatile List<Match> cachedApps;
    private static volatile long cachedAtMs;

    private static List<Match> launchableApps(Context context) {
        List<Match> hit = cachedApps;
        if (hit != null
                && System.currentTimeMillis() - cachedAtMs < CACHE_TTL_MS) {
            return hit;
        }
        synchronized (InstalledApps.class) {
            hit = cachedApps;
            if (hit != null && System.currentTimeMillis() - cachedAtMs
                    < CACHE_TTL_MS) return hit;
            PackageManager pm = context.getPackageManager();
            Intent launcher = new Intent(Intent.ACTION_MAIN)
                    .addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> found;
            if (android.os.Build.VERSION.SDK_INT >= 33) {
                found = pm.queryIntentActivities(launcher,
                        PackageManager.ResolveInfoFlags.of(0));
            } else {
                found = pm.queryIntentActivities(launcher, 0);
            }
            List<Match> apps = new ArrayList<>();
            Set<String> seenPackages = new HashSet<>();
            for (ResolveInfo info : found) {
                if (info.activityInfo == null) continue;
                String pkg = info.activityInfo.packageName;
                if (pkg == null || !seenPackages.add(pkg)) continue;
                CharSequence rawLabel;
                try {
                    rawLabel = info.loadLabel(pm);
                } catch (Exception e) {
                    // App removed mid-query (Realme updates): skip it
                    // instead of failing the whole resolution.
                    continue;
                }
                apps.add(new Match(pkg,
                        rawLabel == null ? pkg : rawLabel.toString(), 0));
            }
            cachedApps = apps;
            cachedAtMs = System.currentTimeMillis();
            return apps;
        }
    }

    static Match resolve(Context context, String requested) {
        String query = normalize(requested);
        if (query.isEmpty()) return null;
        List<Match> matches = new ArrayList<>();
        for (Match app : launchableApps(context)) {
            int score = score(query, app.label, app.packageName);
            if (score > 0) {
                matches.add(new Match(app.packageName, app.label, score));
            }
        }
        if (matches.isEmpty()) return null;
        matches.sort((a, b) -> Integer.compare(b.score, a.score));
        Match best = matches.get(0);
        if (best.score < 55) return null;
        if (matches.size() > 1) {
            Match second = matches.get(1);
            if (second.score >= best.score - 4
                    && !normalize(second.label).equals(normalize(best.label))
                    && best.score < 100) {
                throw new IllegalStateException(
                        "في أكتر من تطبيق قريب من الاسم: " + best.label
                                + " و" + second.label
                                + ". قولي الاسم كامل.");
            }
        }
        return best;
    }

    private static int score(String query, String label, String pkg) {
        String normalizedLabel = normalize(label);
        String compactQuery = query.replace(" ", "");
        String compactLabel = normalizedLabel.replace(" ", "");
        if (query.equals(normalizedLabel) || compactQuery.equals(compactLabel)) {
            return 100;
        }
        String[] canonical = ALIASES.get(query);
        if (canonical != null) {
            for (String name : canonical) {
                String target = normalize(name);
                if (target.equals(normalizedLabel)
                        || target.replace(" ", "").equals(compactLabel)) {
                    return 99;
                }
                if (normalizedLabel.startsWith(target + " ")
                        || normalizedLabel.contains(" " + target + " ")
                        || normalizedLabel.endsWith(" " + target)) {
                    return 94;
                }
            }
        }
        String packageTail = pkg.substring(pkg.lastIndexOf('.') + 1);
        if (compactQuery.equals(normalize(packageTail).replace(" ", ""))) return 92;
        if (normalizedLabel.startsWith(query + " ")
                || normalizedLabel.endsWith(" " + query)) return 88;
        if (compactLabel.startsWith(compactQuery) && compactQuery.length() >= 3) {
            return 84;
        }
        if (normalizedLabel.contains(query) && query.length() >= 3) return 78;
        if (query.contains(normalizedLabel) && normalizedLabel.length() >= 3) {
            return 74;
        }
        int overlap = tokenOverlap(query, normalizedLabel);
        if (overlap > 0) return 58 + Math.min(18, overlap * 6);
        if (compactQuery.length() >= 4 && compactLabel.length() >= 4
                && Math.abs(compactQuery.length()
                        - compactLabel.length()) <= 3) {
            int distance = editDistance(compactQuery, compactLabel);
            int allowed = Math.max(1, Math.min(compactQuery.length(),
                    compactLabel.length()) / 4);
            if (distance <= allowed) return 72 - distance * 5;
        }
        return 0;
    }

    private static int tokenOverlap(String query, String label) {
        Set<String> labelTokens = new HashSet<>();
        for (String token : label.split(" ")) labelTokens.add(token);
        int count = 0;
        for (String token : query.split(" ")) {
            if (token.length() >= 3 && labelTokens.contains(token)) count++;
        }
        return count;
    }

    private static int editDistance(String a, String b) {
        int[] previous = new int[b.length() + 1];
        int[] current = new int[b.length() + 1];
        for (int j = 0; j <= b.length(); j++) previous[j] = j;
        for (int i = 1; i <= a.length(); i++) {
            current[0] = i;
            for (int j = 1; j <= b.length(); j++) {
                int cost = a.charAt(i - 1) == b.charAt(j - 1) ? 0 : 1;
                current[j] = Math.min(Math.min(
                        current[j - 1] + 1, previous[j] + 1),
                        previous[j - 1] + cost);
            }
            int[] swap = previous;
            previous = current;
            current = swap;
        }
        return previous[b.length()];
    }

    static String normalize(String value) {
        String out = value == null ? "" : value.toLowerCase();
        out = out.replaceAll("[\\u064B-\\u0652\\u0640]", "");
        out = out.replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا')
                .replace('ؤ', 'و').replace('ئ', 'ي').replace('ى', 'ي')
                .replace('ة', 'ه');
        out = out.replaceAll("[^\\p{L}\\p{N}]+", " ").trim();
        StringBuilder result = new StringBuilder();
        for (String token : out.split("\\s+")) {
            if (token.isEmpty()) continue;
            if (token.startsWith("ال") && token.length() > 3) {
                token = token.substring(2);
            }
            if (result.length() > 0) result.append(' ');
            result.append(token);
        }
        return result.toString();
    }
}
