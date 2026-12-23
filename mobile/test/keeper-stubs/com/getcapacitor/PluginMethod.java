package com.getcapacitor;

import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;

/** Test-only: Capacitor's mark on a method a page may call. */
@Retention(RetentionPolicy.RUNTIME)
public @interface PluginMethod {}
