package android.widget;

import android.content.Context;

/** Test-only: a toast, recorded on its context when shown. */
public class Toast {

    public static final int LENGTH_LONG = 1;

    private final Context context;
    private final CharSequence text;

    private Toast(Context context, CharSequence text) {
        this.context = context;
        this.text = text;
    }

    public static Toast makeText(Context context, CharSequence text, int duration) {
        return new Toast(context, text);
    }

    public void show() {
        context.toasts.add(text.toString());
    }
}
