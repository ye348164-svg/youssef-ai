package com.youssefai.app;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * Minimal file provider for camera captures (no AndroidX dependency).
 * Serves only files inside cacheDir/camera, so the system camera app
 * can write the photo through a content:// URI with a temporary grant
 * and the app can read it back as a normal attachment. No CAMERA
 * permission is needed: the system camera app does the capture.
 */
public class CameraFileProvider extends ContentProvider {
    static final String AUTHORITY = "com.youssefai.app.fileprovider";

    static Uri uriFor(File file) {
        return new Uri.Builder().scheme("content").authority(AUTHORITY)
                .appendPath(file.getName()).build();
    }

    private File fileFor(Uri uri) throws FileNotFoundException {
        if (getContext() == null) throw new FileNotFoundException("no context");
        String name = uri.getLastPathSegment();
        if (name == null || name.contains("/") || name.contains("..")) {
            throw new FileNotFoundException("bad name");
        }
        File dir = new File(getContext().getCacheDir(), "camera");
        File file = new File(dir, name);
        try {
            if (!file.getCanonicalPath().startsWith(
                    dir.getCanonicalPath() + File.separator)) {
                throw new FileNotFoundException("outside camera dir");
            }
        } catch (java.io.IOException e) {
            throw new FileNotFoundException("bad path");
        }
        return file;
    }

    @Override public boolean onCreate() { return true; }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode)
            throws FileNotFoundException {
        File file = fileFor(uri);
        // Honour the exact mode: some camera apps open "rw"/"rwt"
        // and fail if handed a write-only descriptor.
        String m = mode == null ? "r" : mode;
        int flags;
        switch (m) {
            case "w":
            case "wt":
                flags = ParcelFileDescriptor.MODE_CREATE
                        | ParcelFileDescriptor.MODE_WRITE_ONLY
                        | ParcelFileDescriptor.MODE_TRUNCATE;
                break;
            case "wa":
                flags = ParcelFileDescriptor.MODE_CREATE
                        | ParcelFileDescriptor.MODE_WRITE_ONLY
                        | ParcelFileDescriptor.MODE_APPEND;
                break;
            case "rw":
                flags = ParcelFileDescriptor.MODE_CREATE
                        | ParcelFileDescriptor.MODE_READ_WRITE;
                break;
            case "rwt":
                flags = ParcelFileDescriptor.MODE_CREATE
                        | ParcelFileDescriptor.MODE_READ_WRITE
                        | ParcelFileDescriptor.MODE_TRUNCATE;
                break;
            default:
                flags = ParcelFileDescriptor.MODE_READ_ONLY;
                break;
        }
        if (m.contains("w")) {
            File parent = file.getParentFile();
            if (parent != null) parent.mkdirs();
        }
        return ParcelFileDescriptor.open(file, flags);
    }

    @Override public Cursor query(Uri uri, String[] projection,
                                  String selection, String[] selectionArgs,
                                  String sortOrder) {
        MatrixCursor cursor = new MatrixCursor(
                new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE});
        try {
            File file = fileFor(uri);
            cursor.addRow(new Object[]{file.getName(), file.length()});
        } catch (FileNotFoundException ignored) {}
        return cursor;
    }

    @Override public String getType(Uri uri) { return "image/jpeg"; }
    @Override public Uri insert(Uri uri, ContentValues values) { return null; }
    @Override public int delete(Uri uri, String s, String[] a) { return 0; }
    @Override public int update(Uri uri, ContentValues v, String s,
                                 String[] a) { return 0; }
}
