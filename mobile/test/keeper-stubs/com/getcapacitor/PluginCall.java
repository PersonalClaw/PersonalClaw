package com.getcapacitor;

import java.util.Map;

/** Test-only: a call from a page, with its options, answered once by resolve or reject. */
public class PluginCall {

    private final Map<String, String> options;
    public JSObject resolved;
    public String rejected;
    public int answers;

    public PluginCall(Map<String, String> options) {
        this.options = options;
    }

    public String getString(String name) {
        return options.get(name);
    }

    public void resolve(JSObject data) {
        answers++;
        resolved = data;
    }

    public void reject(String msg) {
        answers++;
        rejected = msg;
    }
}
