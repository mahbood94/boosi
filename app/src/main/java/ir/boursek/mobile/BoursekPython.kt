package ir.boursek.mobile

import android.content.Context
import com.chaquo.python.AndroidPlatform
import com.chaquo.python.PyObject
import com.chaquo.python.Python

object BoursekPython {
    @Synchronized
    fun ensureStarted(context: Context) {
        if (!Python.isStarted()) Python.start(AndroidPlatform(context.applicationContext))
    }

    fun call(context: Context, function: String, vararg args: Any?): String {
        ensureStarted(context)
        val result: PyObject = Python.getInstance().getModule("native_api").callAttr(function, *args)
        return result.toString()
    }

    fun configure(context: Context, credentials: BoursekCredentials): String {
        val home = context.filesDir.resolve("Boursek").absolutePath
        return call(context, "configure", home, credentials.brsKey, credentials.fundaiKey)
    }
}
