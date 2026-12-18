package com.getcapacitor;

/** Test-only: the app's navigation list, and whether it asks for the legacy bridge. */
public class CapConfig {

    private final String[] allowNavigation;

    /** The config's {@code android.useLegacyBridge}: the probe's {@code bridge legacy} sets it. */
    public boolean useLegacyBridge;

    public CapConfig(String[] allowNavigation) {
        this.allowNavigation = allowNavigation;
    }

    public String[] getAllowNavigation() {
        return allowNavigation;
    }

    public boolean isUsingLegacyBridge() {
        return useLegacyBridge;
    }
}
