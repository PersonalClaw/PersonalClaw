package android.app;

import android.content.Context;
import android.content.DialogInterface;

/** Test-only: a dialog the test can press, cancel or see dismissed, as Android's would be. */
public class AlertDialog implements DialogInterface {

    public static final int BUTTON_POSITIVE = -1;
    public static final int BUTTON_NEGATIVE = -2;

    private final Activity activity;
    public CharSequence title;
    public CharSequence message;
    private DialogInterface.OnClickListener positive;
    private DialogInterface.OnClickListener negative;
    private DialogInterface.OnCancelListener onCancel;
    private DialogInterface.OnDismissListener onDismiss;
    public boolean showing;

    private AlertDialog(Activity activity) {
        this.activity = activity;
    }

    public void setOnDismissListener(DialogInterface.OnDismissListener listener) {
        onDismiss = listener;
    }

    public void show() {
        showing = true;
        activity.dialogs.add(this);
    }

    /** As Android does: a dialog that is cancelled calls its cancel listener, then is dismissed. */
    @Override
    public void cancel() {
        if (!showing) return;
        if (onCancel != null) onCancel.onCancel(this);
        dismiss();
    }

    private void dismiss() {
        if (!showing) return;
        showing = false;
        if (onDismiss != null) onDismiss.onDismiss(this);
    }

    /** The owner presses a button: its listener runs, then the dialog is dismissed. */
    public void press(int which) {
        if (!showing) throw new IllegalStateException("no dialog showing to press");
        DialogInterface.OnClickListener listener = which == BUTTON_POSITIVE ? positive : negative;
        if (listener != null) listener.onClick(this, which);
        dismiss();
    }

    public static class Builder {

        private final AlertDialog dialog;

        public Builder(Context context) {
            dialog = new AlertDialog((Activity) context);
        }

        public Builder setTitle(CharSequence title) {
            dialog.title = title;
            return this;
        }

        public Builder setMessage(CharSequence message) {
            dialog.message = message;
            return this;
        }

        public Builder setPositiveButton(CharSequence text, DialogInterface.OnClickListener listener) {
            dialog.positive = listener;
            return this;
        }

        public Builder setNegativeButton(CharSequence text, DialogInterface.OnClickListener listener) {
            dialog.negative = listener;
            return this;
        }

        public Builder setOnCancelListener(DialogInterface.OnCancelListener listener) {
            dialog.onCancel = listener;
            return this;
        }

        public AlertDialog create() {
            return dialog;
        }
    }
}
