package com.youssefai.game;

import android.app.Activity;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.os.Bundle;
import android.view.MotionEvent;
import android.view.View;

import java.util.Random;

/** Tap the star before it moves. A real, tiny, playable game — no libraries. */
public class MainActivity extends Activity {
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(new GameView(this));
    }

    static class GameView extends View {
        private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Random random = new Random();
        private float starX = 200, starY = 300;
        private int score = 0;

        GameView(Context context) { super(context); }

        @Override protected void onDraw(Canvas canvas) {
            canvas.drawColor(Color.rgb(16, 20, 36));
            paint.setColor(Color.WHITE);
            paint.setTextSize(56f);
            canvas.drawText("النقاط: " + score, 40, 90, paint);
            paint.setTextSize(40f);
            canvas.drawText("دوس على النجمة!", 40, 150, paint);
            paint.setColor(Color.rgb(245, 197, 66));
            canvas.drawCircle(starX, starY, 60f, paint);
        }

        @Override public boolean onTouchEvent(MotionEvent event) {
            if (event.getAction() == MotionEvent.ACTION_DOWN) {
                double distance = Math.hypot(event.getX() - starX, event.getY() - starY);
                if (distance <= 80) {
                    score++;
                    starX = 80 + random.nextFloat() * Math.max(1, getWidth() - 160);
                    starY = 220 + random.nextFloat() * Math.max(1, getHeight() - 320);
                    invalidate();
                }
            }
            return true;
        }
    }
}
