package com.netdrop.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.content.Context;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Bundle;
import android.os.Looper;
import android.os.SystemClock;
import androidx.core.content.ContextCompat;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

/**
 * Plugin GPS natif 1 Hz basé sur LocationManager.
 * Évite la mise en lot de 10-15 s introduite par @capacitor/geolocation
 * (LocationRequest.Builder(10000) + setMaxUpdateDelayMillis(timeout)).
 */
@CapacitorPlugin(name = "NetDropGps")
public class NetDropGpsPlugin extends Plugin {

    private LocationManager locationManager;
    private LocationListener gpsListener;
    private LocationListener networkListener;
    private boolean watching = false;
    private long lastGpsFixElapsedMs = 0L;

    @Override
    public void load() {
        locationManager = (LocationManager) getContext().getSystemService(Context.LOCATION_SERVICE);
    }

    private boolean hasLocationPermission() {
        Context ctx = getContext();
        int fine = ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_FINE_LOCATION);
        int coarse = ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_COARSE_LOCATION);
        return fine == PackageManager.PERMISSION_GRANTED || coarse == PackageManager.PERMISSION_GRANTED;
    }

    private void emitLocation(Location loc, String providerLabel) {
        if (loc == null) {
            return;
        }
        JSObject obj = new JSObject();
        obj.put("latitude", loc.getLatitude());
        obj.put("longitude", loc.getLongitude());
        obj.put("accuracy", loc.hasAccuracy() ? loc.getAccuracy() : 20.0);
        obj.put("speed", loc.hasSpeed() ? loc.getSpeed() : 0.0);
        obj.put("heading", loc.hasBearing() ? loc.getBearing() : -1.0);
        obj.put("timestamp", loc.getTime());
        obj.put("provider", providerLabel != null ? providerLabel : (loc.getProvider() != null ? loc.getProvider() : ""));
        notifyListeners("gpsPosition", obj);
    }

    @SuppressLint("MissingPermission")
    private void stopInternal() {
        watching = false;
        if (locationManager == null) {
            gpsListener = null;
            networkListener = null;
            return;
        }
        if (gpsListener != null) {
            try {
                locationManager.removeUpdates(gpsListener);
            } catch (Exception ignored) {
            }
            gpsListener = null;
        }
        if (networkListener != null) {
            try {
                locationManager.removeUpdates(networkListener);
            } catch (Exception ignored) {
            }
            networkListener = null;
        }
    }

    @SuppressLint("MissingPermission")
    @PluginMethod
    public void startWatch(PluginCall call) {
        if (!hasLocationPermission()) {
            call.reject("Autorisation GPS refusée.");
            return;
        }
        if (locationManager == null) {
            locationManager = (LocationManager) getContext().getSystemService(Context.LOCATION_SERVICE);
        }
        if (locationManager == null) {
            call.reject("Service de localisation indisponible.");
            return;
        }

        final int intervalMs = Math.max(500, call.getInt("intervalMs", 1000));
        final int netIntervalMs = Math.max(2000, intervalMs);

        getActivity().runOnUiThread(() -> {
            stopInternal();
            watching = true;

            boolean gpsAttached = false;
            boolean netAttached = false;

            gpsListener = new LocationListener() {
                @Override
                public void onLocationChanged(Location location) {
                    if (!watching || location == null) {
                        return;
                    }
                    lastGpsFixElapsedMs = SystemClock.elapsedRealtime();
                    emitLocation(location, "gps");
                }

                @Override
                public void onStatusChanged(String provider, int status, Bundle extras) {
                }

                @Override
                public void onProviderEnabled(String provider) {
                }

                @Override
                public void onProviderDisabled(String provider) {
                }
            };

            networkListener = new LocationListener() {
                @Override
                public void onLocationChanged(Location location) {
                    if (!watching || location == null) {
                        return;
                    }
                    long ageSinceGps = SystemClock.elapsedRealtime() - lastGpsFixElapsedMs;
                    if (lastGpsFixElapsedMs == 0L || ageSinceGps > 5000L) {
                        emitLocation(location, "network");
                    }
                }

                @Override
                public void onStatusChanged(String provider, int status, Bundle extras) {
                }

                @Override
                public void onProviderEnabled(String provider) {
                }

                @Override
                public void onProviderDisabled(String provider) {
                }
            };

            try {
                if (locationManager.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                    locationManager.requestLocationUpdates(
                        LocationManager.GPS_PROVIDER,
                        intervalMs,
                        0f,
                        gpsListener,
                        Looper.getMainLooper()
                    );
                    gpsAttached = true;
                }
            } catch (Exception ignored) {
            }

            try {
                if (locationManager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                    locationManager.requestLocationUpdates(
                        LocationManager.NETWORK_PROVIDER,
                        netIntervalMs,
                        0f,
                        networkListener,
                        Looper.getMainLooper()
                    );
                    netAttached = true;
                }
            } catch (Exception ignored) {
            }

            if (!gpsAttached && !netAttached) {
                stopInternal();
                call.reject("GPS désactivé ou indisponible.");
                return;
            }

            // Émission immédiate de la dernière position si récente (<= 5 s)
            try {
                Location bestLast = null;
                long nowElapsedNanos = SystemClock.elapsedRealtimeNanos();
                String[] providers = new String[] { LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER };
                for (String p : providers) {
                    Location candidate = locationManager.getLastKnownLocation(p);
                    if (candidate == null) {
                        continue;
                    }
                    long ageNs = nowElapsedNanos - candidate.getElapsedRealtimeNanos();
                    if (ageNs <= 5_000_000_000L) {
                        if (bestLast == null || candidate.getAccuracy() < bestLast.getAccuracy()) {
                            bestLast = candidate;
                        }
                    }
                }
                if (bestLast != null) {
                    if (LocationManager.GPS_PROVIDER.equals(bestLast.getProvider())) {
                        lastGpsFixElapsedMs = SystemClock.elapsedRealtime();
                    }
                    emitLocation(bestLast, bestLast.getProvider());
                }
            } catch (Exception ignored) {
            }

            call.resolve();
        });
    }

    @PluginMethod
    public void stopWatch(PluginCall call) {
        if (getActivity() != null) {
            getActivity().runOnUiThread(() -> {
                stopInternal();
                call.resolve();
            });
        } else {
            stopInternal();
            call.resolve();
        }
    }

    @Override
    protected void handleOnDestroy() {
        stopInternal();
        super.handleOnDestroy();
    }
}
