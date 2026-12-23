package com.getcapacitor;

import java.util.TreeMap;

/** Test-only: an answer's fields, in key order. */
public class JSObject extends TreeMap<String, Object> {

    public JSObject put(String key, String value) {
        super.put(key, value);
        return this;
    }

    public JSObject put(String key, boolean value) {
        super.put(key, value);
        return this;
    }
}
