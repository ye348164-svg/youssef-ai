package com.youssefai.game;

import android.app.Activity;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.MotionEvent;
import android.view.View;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;

/**
 * Star Collector for Android: drag the green player, collect stars, dodge
 * the red chasers. 5 levels, combo scoring, 3 lives, shield power-up,
 * saved best score and ToneGenerator sound. No libraries, one file.
 * Built from the X Ai android-game template; an APK needs the Android SDK.
 */
public class MainActivity extends Activity {
    private GameView view;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        view = new GameView(this);
        setContentView(view);
    }

    @Override protected void onPause() {
        super.onPause();
        if (view != null) view.pauseGame();
    }

    @Override protected void onResume() {
        super.onResume();
        if (view != null) view.resumeGame();
    }

    static class Body {
        float x, y, r;
        Body(float x, float y, float r) { this.x = x; this.y = y; this.r = r; }
    }

    static class GameView extends View {
        private static final int MAX_LEVEL = 5;
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Random random = new Random();
        private final Handler handler = new Handler(Looper.getMainLooper());
        private final SharedPreferences prefs;
        private final ToneGenerator tones;
        private final List<Body> stars = new ArrayList<>();
        private final List<Body> enemies = new ArrayList<>();

        private Body player;
        private Body shieldPickup;
        private int score = 0;
        private int level = 1;
        private int lives = 3;
        private int combo = 0;
        private int best;
        private long invincibleUntil = 0;
        private long shieldUntil = 0;
        private long lastFrame = 0;
        private boolean playing = false;
        private boolean gameOver = false;
        private boolean won = false;
        private boolean started = false;
        private boolean soundOn;
        private int difficulty; // 0 easy, 1 normal, 2 hard
        private int unlockedLevel;
        private int gamesPlayed;
        private int wins;

        private final Runnable loop = new Runnable() {
            @Override public void run() {
                if (!playing) return;
                long now = System.currentTimeMillis();
                float dt = lastFrame == 0 ? 0.016f
                        : Math.min((now - lastFrame) / 1000f, 0.05f);
                lastFrame = now;
                update(dt, now);
                invalidate();
                handler.postDelayed(this, 16);
            }
        };

        GameView(Context context) {
            super(context);
            prefs = context.getSharedPreferences("xai-game", MODE_PRIVATE);
            best = prefs.getInt("best", 0);
            soundOn = prefs.getBoolean("setting-sound", true);
            difficulty = prefs.getInt("setting-difficulty", 1);
            unlockedLevel = Math.max(1, prefs.getInt("progress-unlocked-level", 1));
            gamesPlayed = prefs.getInt("progress-games-played", 0);
            wins = prefs.getInt("progress-wins", 0);
            ToneGenerator created;
            try {
                created = new ToneGenerator(AudioManager.STREAM_MUSIC, 55);
            } catch (RuntimeException e) {
                created = null;
            }
            tones = created;
            setFocusable(true);
        }

        private void beep(int tone, int ms) {
            if (soundOn && tones != null) tones.startTone(tone, ms);
        }

        private String difficultyLabel() {
            return difficulty == 0 ? "سهلة" : difficulty == 2 ? "صعبة" : "عادية";
        }

        private void saveSettingsProgress() {
            prefs.edit()
                    .putBoolean("setting-sound", soundOn)
                    .putInt("setting-difficulty", difficulty)
                    .putInt("progress-unlocked-level", unlockedLevel)
                    .putInt("progress-games-played", gamesPlayed)
                    .putInt("progress-wins", wins)
                    .putInt("best", best)
                    .apply();
        }

        private float place(float radius, float span) {
            return radius + random.nextFloat() * Math.max(1f, span - radius * 2);
        }

        private void setupLevel() {
            int width = Math.max(getWidth(), 720);
            int height = Math.max(getHeight(), 720);
            stars.clear();
            enemies.clear();
            for (int i = 0; i < 4 + level; i++) {
                stars.add(new Body(place(36, width), 220 + place(36, height - 260), 30));
            }
            float speed = (130f + level * 42f) * (difficulty == 0 ? 0.8f : difficulty == 2 ? 1.25f : 1f);
            for (int i = 0; i < Math.min(2 + level, 8); i++) {
                Body enemy = new Body(place(44, width), 220 + place(44, height - 260), 40);
                if (player != null
                        && Math.hypot(enemy.x - player.x, enemy.y - player.y) < 260) {
                    enemy.x = width - enemy.x;
                }
                enemies.add(enemy);
            }
            enemySpeed = speed;
            shieldPickup = null;
        }

        private float enemySpeed = 170f;

        private void reset() {
            player = new Body(Math.max(getWidth(), 720) / 2f,
                    Math.max(getHeight(), 720) / 2f, 42);
            score = 0;
            level = 1;
            lives = difficulty == 0 ? 4 : difficulty == 2 ? 2 : 3;
            combo = 0;
            invincibleUntil = 0;
            shieldUntil = 0;
            gameOver = false;
            won = false;
            setupLevel();
        }

        void pauseGame() {
            playing = false;
            handler.removeCallbacks(loop);
        }

        void resumeGame() {
            if (started && !gameOver && !playing) {
                playing = true;
                lastFrame = 0;
                handler.post(loop);
            }
        }

        private void startGame() {
            gamesPlayed++;
            saveSettingsProgress();
            reset();
            started = true;
            playing = true;
            lastFrame = 0;
            handler.removeCallbacks(loop);
            handler.post(loop);
            beep(ToneGenerator.TONE_PROP_BEEP, 90);
            invalidate();
        }

        private void endGame(boolean victory) {
            won = victory;
            gameOver = true;
            playing = false;
            handler.removeCallbacks(loop);
            if (score > best) best = score;
            if (victory) wins++;
            unlockedLevel = Math.max(unlockedLevel, level);
            saveSettingsProgress();
            beep(victory ? ToneGenerator.TONE_PROP_ACK
                    : ToneGenerator.TONE_PROP_NACK, 320);
            invalidate();
        }

        private void update(float dt, long now) {
            if (player == null) return;
            for (int i = stars.size() - 1; i >= 0; i--) {
                Body star = stars.get(i);
                if (Math.hypot(player.x - star.x, player.y - star.y)
                        < player.r + star.r) {
                    stars.remove(i);
                    combo++;
                    score += 10 + Math.min(combo - 1, 10);
                    beep(ToneGenerator.TONE_PROP_BEEP, 55);
                    if (stars.size() == 2 && shieldPickup == null) {
                        shieldPickup = new Body(place(36, Math.max(getWidth(), 720)),
                                220 + place(36, Math.max(getHeight(), 720) - 260), 32);
                    }
                }
            }
            if (stars.isEmpty()) {
                score += 40 + level * 10;
                if (level >= MAX_LEVEL) {
                    endGame(true);
                    return;
                }
                level++;
                unlockedLevel = Math.max(unlockedLevel, level);
                saveSettingsProgress();
                setupLevel();
                beep(ToneGenerator.TONE_PROP_ACK, 160);
                return;
            }
            if (shieldPickup != null
                    && Math.hypot(player.x - shieldPickup.x,
                            player.y - shieldPickup.y) < player.r + shieldPickup.r) {
                shieldPickup = null;
                shieldUntil = now + 8000;
                score += 15;
                beep(ToneGenerator.TONE_PROP_ACK, 120);
            }
            for (Body enemy : enemies) {
                double vx = player.x - enemy.x;
                double vy = player.y - enemy.y;
                double dist = Math.max(Math.hypot(vx, vy), 1);
                enemy.x += (float) (vx / dist) * enemySpeed * dt;
                enemy.y += (float) (vy / dist) * enemySpeed * dt;
                if (dist < player.r + enemy.r && now > invincibleUntil) {
                    if (now < shieldUntil) {
                        shieldUntil = 0;
                        invincibleUntil = now + 1200;
                        beep(ToneGenerator.TONE_PROP_ACK, 120);
                    } else {
                        lives--;
                        combo = 0;
                        invincibleUntil = now + 1400;
                        beep(ToneGenerator.TONE_PROP_NACK, 180);
                        if (lives <= 0) {
                            endGame(false);
                            return;
                        }
                    }
                }
            }
            if (score > best) {
                best = score;
                saveSettingsProgress();
            }
        }

        @Override protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            int[] skies = {Color.rgb(16, 20, 36), Color.rgb(32, 18, 48),
                    Color.rgb(10, 38, 34), Color.rgb(48, 28, 12),
                    Color.rgb(48, 12, 26)};
            canvas.drawColor(skies[Math.min(level, MAX_LEVEL) - 1]);
            paint.setColor(Color.WHITE);
            paint.setTextSize(50f);
            canvas.drawText("النقاط: " + score + "   المستوى: " + level, 36, 84, paint);
            StringBuilder hearts = new StringBuilder();
            for (int i = 0; i < Math.max(lives, 0); i++) hearts.append("♥");
            canvas.drawText("القلوب: " + hearts + "   الأعلى: " + best, 36, 150, paint);

            if (!started || gameOver) {
                paint.setTextAlign(Paint.Align.CENTER);
                paint.setTextSize(72f);
                String title = !started ? "جاهز؟"
                        : won ? "كسبت! 🏆" : "خلصت اللعبة";
                canvas.drawText(title, getWidth() / 2f, getHeight() / 2f - 60, paint);
                paint.setTextSize(44f);
                paint.setColor(Color.rgb(220, 220, 230));
                String hint = !started
                        ? "حرّك صباعك: اجمع النجوم واهرب من الحمر"
                        : "نقاطك " + score + " · دوس عشان تلعب تاني";
                canvas.drawText(hint, getWidth() / 2f, getHeight() / 2f + 20, paint);
                paint.setTextSize(38f);
                paint.setColor(Color.rgb(250, 204, 21));
                canvas.drawText("الصوت: " + (soundOn ? "شغال" : "مقفول")
                        + " · الصعوبة: " + difficultyLabel(),
                        getWidth() / 2f, getHeight() / 2f + 105, paint);
                paint.setColor(Color.rgb(190, 210, 235));
                canvas.drawText("تقدم محفوظ: مرحلة " + unlockedLevel
                        + " · مباريات " + gamesPlayed + " · فوز " + wins,
                        getWidth() / 2f, getHeight() / 2f + 165, paint);
                paint.setTextSize(34f);
                canvas.drawText("دوس أعلى الشاشة يمين للصوت وشمال للصعوبة",
                        getWidth() / 2f, getHeight() / 2f + 225, paint);
                paint.setTextAlign(Paint.Align.LEFT);
                return;
            }

            paint.setColor(Color.rgb(245, 197, 66));
            for (Body star : stars) {
                canvas.drawCircle(star.x, star.y, star.r, paint);
                paint.setColor(Color.rgb(255, 230, 150));
                canvas.drawCircle(star.x - 8, star.y - 8, 9, paint);
                paint.setColor(Color.rgb(245, 197, 66));
            }
            if (shieldPickup != null) {
                paint.setColor(Color.rgb(56, 189, 248));
                canvas.drawCircle(shieldPickup.x, shieldPickup.y,
                        shieldPickup.r, paint);
                paint.setColor(Color.WHITE);
                paint.setTextSize(38f);
                paint.setTextAlign(Paint.Align.CENTER);
                canvas.drawText("درع", shieldPickup.x, shieldPickup.y + 13, paint);
                paint.setTextAlign(Paint.Align.LEFT);
            }
            for (Body enemy : enemies) {
                paint.setColor(Color.rgb(239, 68, 68));
                canvas.drawCircle(enemy.x, enemy.y, enemy.r, paint);
                paint.setColor(Color.WHITE);
                canvas.drawCircle(enemy.x - 13, enemy.y - 9, 8, paint);
                canvas.drawCircle(enemy.x + 13, enemy.y - 9, 8, paint);
            }
            long now = System.currentTimeMillis();
            boolean blink = now < invincibleUntil && (now / 120) % 2 == 0;
            if (player != null && !blink) {
                if (now < shieldUntil) {
                    paint.setStyle(Paint.Style.STROKE);
                    paint.setStrokeWidth(6f);
                    paint.setColor(Color.rgb(56, 189, 248));
                    canvas.drawCircle(player.x, player.y, player.r + 16, paint);
                    paint.setStyle(Paint.Style.FILL);
                }
                paint.setColor(Color.rgb(163, 230, 53));
                canvas.drawCircle(player.x, player.y, player.r, paint);
                paint.setColor(Color.rgb(10, 10, 12));
                canvas.drawCircle(player.x - 13, player.y - 9, 7, paint);
                canvas.drawCircle(player.x + 13, player.y - 9, 7, paint);
            }
        }

        @Override public boolean onTouchEvent(MotionEvent event) {
            int action = event.getAction();
            if (action == MotionEvent.ACTION_DOWN && (!started || gameOver)) {
                if (event.getY() < 190) {
                    if (event.getX() > getWidth() / 2f) {
                        soundOn = !soundOn;
                    } else {
                        difficulty = (difficulty + 1) % 3;
                    }
                    saveSettingsProgress();
                    beep(ToneGenerator.TONE_PROP_BEEP, 70);
                    invalidate();
                    return true;
                }
                startGame();
                return true;
            }
            if (playing && player != null
                    && (action == MotionEvent.ACTION_DOWN
                            || action == MotionEvent.ACTION_MOVE)) {
                player.x = Math.max(player.r,
                        Math.min(getWidth() - player.r, event.getX()));
                player.y = Math.max(player.r + 170,
                        Math.min(getHeight() - player.r, event.getY()));
                invalidate();
            }
            return true;
        }
    }
}
