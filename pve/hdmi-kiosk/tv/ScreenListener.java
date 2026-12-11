import android.hardware.display.DisplayManager.DisplayListener;
import android.os.Handler;
import android.os.Looper;
import android.view.Display;

public final class ScreenListener implements DisplayListener {
    private final Display display;
    private int previous = Display.STATE_UNKNOWN;

    private ScreenListener(Display display) {
        this.display = display;
    }

    @Override
    public void onDisplayChanged(int id) {
        if (id != display.getDisplayId()) return;
        int state = display.getState();
        if (state == previous) return;
        previous = state;
        if (state == Display.STATE_ON) System.out.println("ON");
        if (state == Display.STATE_OFF) System.out.println("OFF");
    }

    @Override
    public void onDisplayAdded(int id) {}

    @Override
    public void onDisplayRemoved(int id) {}

    public static void main(String[] args) throws Exception {
        Looper.prepare();
        // app_process has no application Context. Use the Android 9 display service directly.
        Class<?> global = Class.forName("android.hardware.display.DisplayManagerGlobal");
        Object manager = global.getMethod("getInstance").invoke(null);
        Display display = (Display) global.getMethod("getRealDisplay", int.class).invoke(manager, 0);
        ScreenListener listener = new ScreenListener(display);
        global.getMethod("registerDisplayListener", DisplayListener.class, Handler.class)
              .invoke(manager, listener, new Handler());
        listener.onDisplayChanged(0);
        Looper.loop();
    }
}
