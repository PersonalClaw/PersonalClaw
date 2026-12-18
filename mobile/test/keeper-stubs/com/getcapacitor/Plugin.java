package com.getcapacitor;

import android.content.Context;
import android.net.Uri;
import androidx.appcompat.app.AppCompatActivity;

/** Test-only: the parts of Capacitor's Plugin the keeper uses. */
public class Plugin {

    protected Bridge bridge;

    public Context getContext() {
        return bridge.getContext();
    }

    public AppCompatActivity getActivity() {
        return bridge.getActivity();
    }

    public void load() {}

    protected void handleOnStart() {}

    public Boolean shouldOverrideLoad(Uri url) {
        return null;
    }
}
