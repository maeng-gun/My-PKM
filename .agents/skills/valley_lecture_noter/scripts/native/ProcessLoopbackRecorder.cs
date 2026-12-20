using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace ProcessLoopbackRecorder
{
    [ComImport]
    [Guid("94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAgileObject
    {
    }

    [ComImport]
    [Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IActivateAudioInterfaceAsyncOperation
    {
        [PreserveSig]
        int GetActivateResult(
            out int activateResult,
            [MarshalAs(UnmanagedType.IUnknown)] out object activatedInterface);
    }

    [ComImport]
    [Guid("41D949AB-9862-444A-80F6-C261334DA5EB")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IActivateAudioInterfaceCompletionHandler
    {
        [PreserveSig]
        int ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation);
    }

    [ComImport]
    [Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        [PreserveSig]
        int Initialize(
            int shareMode,
            uint streamFlags,
            long hnsBufferDuration,
            long hnsPeriodicity,
            ref WAVEFORMATEX pFormat,
            IntPtr audioSessionGuid);

        [PreserveSig]
        int GetBufferSize(out uint pNumBufferFrames);

        [PreserveSig]
        int GetStreamLatency(out long phnsLatency);

        [PreserveSig]
        int GetCurrentPadding(out uint pNumPaddingFrames);

        [PreserveSig]
        int IsFormatSupported(int shareMode, ref WAVEFORMATEX pFormat, out IntPtr ppClosestMatch);

        [PreserveSig]
        int GetMixFormat(out IntPtr ppDeviceFormat);

        [PreserveSig]
        int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);

        [PreserveSig]
        int Start();

        [PreserveSig]
        int Stop();

        [PreserveSig]
        int Reset();

        [PreserveSig]
        int SetEventHandle(IntPtr eventHandle);

        [PreserveSig]
        int GetService([In] ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport]
    [Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        [PreserveSig]
        int GetBuffer(
            out IntPtr ppData,
            out uint pNumFramesToRead,
            out uint pdwFlags,
            out ulong pu64DevicePosition,
            out ulong pu64QPCPosition);

        [PreserveSig]
        int ReleaseBuffer(uint numFramesRead);

        [PreserveSig]
        int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    internal struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS
    {
        public uint TargetProcessId;
        public uint ProcessLoopbackMode;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct AUDIOCLIENT_ACTIVATION_PARAMS
    {
        public uint ActivationType;
        public AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS ProcessLoopbackParams;
    }

    [StructLayout(LayoutKind.Explicit, Size = 24)]
    internal struct PROPVARIANT
    {
        [FieldOffset(0)]
        public ushort vt;
        [FieldOffset(8)]
        public uint cbSize;
        [FieldOffset(16)]
        public IntPtr pBlobData;
    }

    internal sealed class ActivationHandler : IActivateAudioInterfaceCompletionHandler, IAgileObject
    {
        private readonly ManualResetEvent _completed = new ManualResetEvent(false);
        public int ActivateResult = unchecked((int)0x80004005);
        public object ActivatedInterface;

        public int ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation)
        {
            try
            {
                int result;
                object obj;
                int hr = activateOperation.GetActivateResult(out result, out obj);
                ActivateResult = (hr < 0) ? hr : result;
                ActivatedInterface = obj;
            }
            catch (Exception ex)
            {
                ActivateResult = ex.HResult;
            }
            finally
            {
                _completed.Set();
            }
            return 0;
        }

        public bool Wait(int timeoutMs)
        {
            return _completed.WaitOne(timeoutMs);
        }
    }

    internal static class Program
    {
        private const string VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback";
        private const ushort VT_BLOB = 65;
        private const uint AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1;
        private const uint PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0;
        private const int AUDCLNT_SHAREMODE_SHARED = 0;
        private const uint AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000;
        private const uint AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000;
        private const uint AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000;
        private const uint AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000;
        private const uint AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002;

        private static readonly Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2");
        private static readonly Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317");

        [DllImport("mmdevapi.dll", ExactSpelling = true, PreserveSig = true)]
        private static extern int ActivateAudioInterfaceAsync(
            [MarshalAs(UnmanagedType.LPWStr)] string deviceInterfacePath,
            [In] ref Guid riid,
            [In] ref PROPVARIANT activationParams,
            IActivateAudioInterfaceCompletionHandler completionHandler,
            out IActivateAudioInterfaceAsyncOperation activationOperation);

        private static volatile bool _stopRequested = false;

        private static void WriteWavHeader(Stream s, uint sampleRate, ushort channels, ushort bitsPerSample, uint dataBytes)
        {
            uint blockAlign = (uint)(channels * (bitsPerSample / 8));
            uint byteRate = sampleRate * blockAlign;
            uint riffSize = 36 + dataBytes;

            using (var bw = new BinaryWriter(s, Encoding.ASCII, true))
            {
                s.Position = 0;
                bw.Write(Encoding.ASCII.GetBytes("RIFF"));
                bw.Write(riffSize);
                bw.Write(Encoding.ASCII.GetBytes("WAVE"));
                bw.Write(Encoding.ASCII.GetBytes("fmt "));
                bw.Write((uint)16);
                bw.Write((ushort)1); // PCM
                bw.Write(channels);
                bw.Write(sampleRate);
                bw.Write(byteRate);
                bw.Write((ushort)blockAlign);
                bw.Write(bitsPerSample);
                bw.Write(Encoding.ASCII.GetBytes("data"));
                bw.Write(dataBytes);
            }
        }

        private static string EscapeJson(string s)
        {
            if (s == null) return "";
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", " ").Replace("\n", " ");
        }

        private static void PrintUsage()
        {
            Console.WriteLine("ProcessLoopbackRecorder.exe --pid <PID> --out <WAV_PATH> [--max-seconds <SEC>] [--stop-on-silence-sec <SEC>] [--wait-for-audio] [--wait-timeout-sec <SEC>]");
            Console.WriteLine("Records WASAPI Process Loopback audio for the target process tree (Windows 10/11 Build 20348+).");
            Console.WriteLine("Send 'STOP' on stdin to finalize and exit cleanly.");
        }

        [MTAThread]
        private static int Main(string[] args)
        {
            uint targetPid = 0;
            string outPath = null;
            double maxSeconds = 0.0;
            double stopOnSilenceSec = 0.0;
            bool waitForAudio = false;
            double waitTimeoutSec = 300.0;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--help" || a == "-h")
                {
                    PrintUsage();
                    return 0;
                }
                else if (a == "--pid" && i + 1 < args.Length)
                {
                    if (!uint.TryParse(args[++i], out targetPid))
                    {
                        Console.Error.WriteLine("Invalid --pid value");
                        return 2;
                    }
                }
                else if (a == "--out" && i + 1 < args.Length)
                {
                    outPath = args[++i];
                }
                else if (a == "--max-seconds" && i + 1 < args.Length)
                {
                    if (!double.TryParse(args[++i], NumberStyles.Float, CultureInfo.InvariantCulture, out maxSeconds))
                    {
                        Console.Error.WriteLine("Invalid --max-seconds value");
                        return 2;
                    }
                }
                else if (a == "--stop-on-silence-sec" && i + 1 < args.Length)
                {
                    if (!double.TryParse(args[++i], NumberStyles.Float, CultureInfo.InvariantCulture, out stopOnSilenceSec))
                    {
                        Console.Error.WriteLine("Invalid --stop-on-silence-sec value");
                        return 2;
                    }
                }
                else if (a == "--wait-for-audio")
                {
                    waitForAudio = true;
                }
                else if (a == "--wait-timeout-sec" && i + 1 < args.Length)
                {
                    if (!double.TryParse(args[++i], NumberStyles.Float, CultureInfo.InvariantCulture, out waitTimeoutSec))
                    {
                        Console.Error.WriteLine("Invalid --wait-timeout-sec value");
                        return 2;
                    }
                }
            }

            if (targetPid == 0 || string.IsNullOrEmpty(outPath))
            {
                PrintUsage();
                return 2;
            }

            string outDir = Path.GetDirectoryName(Path.GetFullPath(outPath));
            if (!string.IsNullOrEmpty(outDir) && !Directory.Exists(outDir))
            {
                Directory.CreateDirectory(outDir);
            }

            const uint sampleRate = 48000;
            const ushort channels = 2;
            const ushort bitsPerSample = 16;
            const int bytesPerFrame = 4;

            IntPtr paramsPtr = IntPtr.Zero;
            IAudioClient audioClient = null;
            IAudioCaptureClient captureClient = null;

            try
            {
                var actParams = new AUDIOCLIENT_ACTIVATION_PARAMS
                {
                    ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK,
                    ProcessLoopbackParams = new AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS
                    {
                        TargetProcessId = targetPid,
                        ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
                    }
                };

                int paramsSize = Marshal.SizeOf(actParams);
                paramsPtr = Marshal.AllocCoTaskMem(paramsSize);
                Marshal.StructureToPtr(actParams, paramsPtr, false);

                var pv = new PROPVARIANT
                {
                    vt = VT_BLOB,
                    cbSize = (uint)paramsSize,
                    pBlobData = paramsPtr
                };

                var handler = new ActivationHandler();
                Guid iid = IID_IAudioClient;
                IActivateAudioInterfaceAsyncOperation asyncOp;
                int hr = ActivateAudioInterfaceAsync(
                    VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
                    ref iid,
                    ref pv,
                    handler,
                    out asyncOp);

                if (hr < 0)
                {
                    Console.WriteLine(
                        "{\"ok\":false,\"stage\":\"ActivateAudioInterfaceAsync\",\"hresult\":\"0x" +
                        hr.ToString("X8") + "\"}");
                    return 3;
                }

                if (!handler.Wait(10000))
                {
                    Console.WriteLine("{\"ok\":false,\"stage\":\"activation_timeout\"}");
                    return 4;
                }

                if (handler.ActivateResult < 0 || handler.ActivatedInterface == null)
                {
                    Console.WriteLine(
                        "{\"ok\":false,\"stage\":\"ActivateCompleted\",\"hresult\":\"0x" +
                        handler.ActivateResult.ToString("X8") + "\"}");
                    return 5;
                }

                audioClient = (IAudioClient)handler.ActivatedInterface;

                var wfx = new WAVEFORMATEX
                {
                    wFormatTag = 1, // WAVE_FORMAT_PCM
                    nChannels = channels,
                    nSamplesPerSec = sampleRate,
                    wBitsPerSample = bitsPerSample,
                    nBlockAlign = (ushort)bytesPerFrame,
                    nAvgBytesPerSec = sampleRate * (uint)bytesPerFrame,
                    cbSize = 0
                };

                uint streamFlags = AUDCLNT_STREAMFLAGS_LOOPBACK
                                 | AUDCLNT_STREAMFLAGS_EVENTCALLBACK
                                 | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
                                 | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY;

                hr = audioClient.Initialize(
                    AUDCLNT_SHAREMODE_SHARED,
                    streamFlags,
                    0, // event-driven Process Loopback uses 0
                    0,
                    ref wfx,
                    IntPtr.Zero);

                if (hr < 0)
                {
                    Console.WriteLine(
                        "{\"ok\":false,\"stage\":\"IAudioClient.Initialize\",\"hresult\":\"0x" +
                        hr.ToString("X8") + "\"}");
                    return 6;
                }

                EventWaitHandle sampleReadyEvent = new EventWaitHandle(false, EventResetMode.AutoReset);
                hr = audioClient.SetEventHandle(sampleReadyEvent.SafeWaitHandle.DangerousGetHandle());
                if (hr < 0)
                {
                    sampleReadyEvent.Dispose();
                    Console.WriteLine(
                        "{\"ok\":false,\"stage\":\"SetEventHandle\",\"hresult\":\"0x" +
                        hr.ToString("X8") + "\"}");
                    return 6;
                }

                Guid capGuid = IID_IAudioCaptureClient;
                object capObj;
                hr = audioClient.GetService(ref capGuid, out capObj);
                if (hr < 0 || capObj == null)
                {
                    Console.WriteLine(
                        "{\"ok\":false,\"stage\":\"GetService\",\"hresult\":\"0x" +
                        hr.ToString("X8") + "\"}");
                    return 7;
                }
                captureClient = (IAudioCaptureClient)capObj;

                // Listen for STOP command or EOF on stdin
                var stdinThread = new Thread(() =>
                {
                    try
                    {
                        string line;
                        while ((line = Console.In.ReadLine()) != null)
                        {
                            if (line.Trim().StartsWith("STOP", StringComparison.OrdinalIgnoreCase))
                            {
                                _stopRequested = true;
                                break;
                            }
                        }
                        _stopRequested = true;
                    }
                    catch
                    {
                        _stopRequested = true;
                    }
                });
                stdinThread.IsBackground = true;
                stdinThread.Start();

                long totalFrames = 0;
                ulong totalDataBytes = 0;
                long eventSignals = 0;
                long packetsRead = 0;
                long silentPackets = 0;
                long nonSilentPackets = 0;
                double sumSq = 0.0;
                long sampleCount = 0;
                byte[] copyBuf = new byte[65536];
                byte[] silentBuf = new byte[65536];
                bool warnedSilence = false;

                using (sampleReadyEvent)
                using (var fs = new FileStream(outPath, FileMode.Create, FileAccess.ReadWrite, FileShare.Read))
                {
                    WriteWavHeader(fs, sampleRate, channels, bitsPerSample, 0);

                    hr = audioClient.Start();
                    if (hr < 0)
                    {
                        Console.WriteLine(
                            "{\"ok\":false,\"stage\":\"IAudioClient.Start\",\"hresult\":\"0x" +
                            hr.ToString("X8") + "\"}");
                        return 8;
                    }

                    // Signal ready to Python parent
                    if (waitForAudio)
                    {
                        Console.WriteLine(
                            "{\"event\":\"WAITING_FOR_AUDIO\",\"pid\":" + targetPid +
                            ",\"wait_timeout_sec\":" + waitTimeoutSec.ToString("F1", CultureInfo.InvariantCulture) + "}");
                    }
                    else
                    {
                        Console.WriteLine("{\"event\":\"RECORDING_STARTED\",\"pid\":" + targetPid + ",\"mode\":\"event_callback\"}");
                    }
                    Console.Out.Flush();

                    var waitSw = Stopwatch.StartNew();
                    var recSw = new Stopwatch();
                    bool audioDetected = !waitForAudio;
                    int consecutiveLoudPackets = 0;
                    bool timedOutWaiting = false;
                    if (audioDetected)
                    {
                        recSw.Start();
                    }

                    double lastSoundWallSec = 0.0;
                    bool sawSound = false;
                    while (!_stopRequested)
                    {
                        if (!audioDetected)
                        {
                            if (waitTimeoutSec > 0 && waitSw.Elapsed.TotalSeconds >= waitTimeoutSec)
                            {
                                timedOutWaiting = true;
                                break;
                            }
                        }
                        else
                        {
                            if (maxSeconds > 0 && recSw.Elapsed.TotalSeconds >= maxSeconds)
                            {
                                break;
                            }
                            if (stopOnSilenceSec > 0 && sawSound && (recSw.Elapsed.TotalSeconds - lastSoundWallSec) >= stopOnSilenceSec)
                            {
                                break;
                            }
                        }

                        bool signaled = sampleReadyEvent.WaitOne(200);
                        if (signaled)
                        {
                            eventSignals++;
                        }

                        uint packetFrames = 0;
                        hr = captureClient.GetNextPacketSize(out packetFrames);
                        if (hr < 0)
                        {
                            break;
                        }

                        while (packetFrames > 0)
                        {
                            IntPtr dataPtr;
                            uint numFrames;
                            uint flags;
                            ulong devPos;
                            ulong qpcPos;

                            hr = captureClient.GetBuffer(out dataPtr, out numFrames, out flags, out devPos, out qpcPos);
                            if (hr < 0)
                            {
                                break;
                            }

                            packetsRead++;
                            int numBytes = (int)numFrames * bytesPerFrame;
                            if (numBytes > 0)
                            {
                                bool isSilentFlag = (flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0 || dataPtr == IntPtr.Zero;
                                double pktRms = 0.0;
                                double pktSumSq = 0.0;
                                int pktSamples = 0;

                                if (!isSilentFlag)
                                {
                                    if (copyBuf.Length < numBytes)
                                    {
                                        copyBuf = new byte[numBytes];
                                    }
                                    Marshal.Copy(dataPtr, copyBuf, 0, numBytes);
                                    for (int i = 0; i + 1 < numBytes; i += 2)
                                    {
                                        short s = (short)(copyBuf[i] | (copyBuf[i + 1] << 8));
                                        double norm = s / 32768.0;
                                        pktSumSq += norm * norm;
                                        pktSamples++;
                                    }
                                    if (pktSamples > 0)
                                    {
                                        pktRms = Math.Sqrt(pktSumSq / pktSamples);
                                    }
                                }

                                if (!audioDetected)
                                {
                                    if (!isSilentFlag && pktRms > 0.003) // ~ -50.5 dB
                                    {
                                        consecutiveLoudPackets++;
                                        if (consecutiveLoudPackets >= 3)
                                        {
                                            audioDetected = true;
                                            sawSound = true;
                                            recSw.Restart();
                                            lastSoundWallSec = 0.0;
                                            double detDb = (pktRms > 1e-9) ? 20.0 * Math.Log10(pktRms) : -120.0;
                                            Console.WriteLine(
                                                "{\"event\":\"AUDIO_DETECTED\",\"wait_elapsed_sec\":" +
                                                waitSw.Elapsed.TotalSeconds.ToString("F2", CultureInfo.InvariantCulture) +
                                                ",\"rms_db\":" + detDb.ToString("F2", CultureInfo.InvariantCulture) + "}");
                                            Console.Out.Flush();
                                        }
                                    }
                                    else
                                    {
                                        consecutiveLoudPackets = 0;
                                    }
                                }

                                if (audioDetected)
                                {
                                    if (isSilentFlag)
                                    {
                                        silentPackets++;
                                        if (silentBuf.Length < numBytes)
                                        {
                                            silentBuf = new byte[numBytes];
                                        }
                                        fs.Write(silentBuf, 0, numBytes);
                                        sampleCount += (long)numFrames * channels;
                                    }
                                    else
                                    {
                                        nonSilentPackets++;
                                        fs.Write(copyBuf, 0, numBytes);
                                        sumSq += pktSumSq;
                                        sampleCount += pktSamples;
                                        if (pktRms > 0.002) // ~ -54 dB
                                        {
                                            sawSound = true;
                                            lastSoundWallSec = recSw.Elapsed.TotalSeconds;
                                        }
                                    }
                                    totalFrames += numFrames;
                                    totalDataBytes += (ulong)numBytes;
                                }
                            }

                            captureClient.ReleaseBuffer(numFrames);

                            hr = captureClient.GetNextPacketSize(out packetFrames);
                            if (hr < 0)
                            {
                                packetFrames = 0;
                            }
                        }

                        if (audioDetected && !warnedSilence && recSw.Elapsed.TotalSeconds >= 10.0)
                        {
                            double rms10 = (sampleCount > 0) ? Math.Sqrt(sumSq / sampleCount) : 0.0;
                            double db10 = (rms10 > 1e-9) ? 20.0 * Math.Log10(rms10) : -120.0;
                            if (db10 < -60.0)
                            {
                                warnedSilence = true;
                                Console.WriteLine(
                                    "{\"event\":\"SILENCE_WARNING\",\"elapsed_sec\":" +
                                    recSw.Elapsed.TotalSeconds.ToString("F2", CultureInfo.InvariantCulture) +
                                    ",\"rms_db\":" + db10.ToString("F2", CultureInfo.InvariantCulture) +
                                    ",\"event_signals\":" + eventSignals +
                                    ",\"packets_read\":" + packetsRead + "}");
                                Console.Out.Flush();
                            }
                        }
                    }

                    audioClient.Stop();

                    uint clampedDataBytes = (totalDataBytes > uint.MaxValue - 36)
                        ? (uint.MaxValue - 36)
                        : (uint)totalDataBytes;
                    WriteWavHeader(fs, sampleRate, channels, bitsPerSample, clampedDataBytes);
                    fs.Flush();

                    if (timedOutWaiting)
                    {
                        Console.WriteLine(
                            "{\"ok\":false,\"event\":\"WAIT_AUDIO_TIMEOUT\",\"wait_elapsed_sec\":" +
                            waitSw.Elapsed.TotalSeconds.ToString("F2", CultureInfo.InvariantCulture) + "}");
                        Console.Out.Flush();
                        return 10;
                    }
                }

                double durationSec = totalFrames / (double)sampleRate;
                double rms = (sampleCount > 0) ? Math.Sqrt(sumSq / sampleCount) : 0.0;
                double rmsDb = (rms > 1e-9) ? 20.0 * Math.Log10(rms) : -120.0;
                bool silentWarning = rmsDb < -60.0;

                Console.WriteLine(
                    "{\"ok\":true,\"event\":\"RECORDING_DONE\",\"frames\":" + totalFrames +
                    ",\"event_signals\":" + eventSignals +
                    ",\"packets_read\":" + packetsRead +
                    ",\"silent_packets\":" + silentPackets +
                    ",\"non_silent_packets\":" + nonSilentPackets +
                    ",\"duration_sec\":" + durationSec.ToString("F3", CultureInfo.InvariantCulture) +
                    ",\"rms_db\":" + rmsDb.ToString("F2", CultureInfo.InvariantCulture) +
                    ",\"bytes\":" + totalDataBytes +
                    ",\"silent_warning\":" + (silentWarning ? "true" : "false") +
                    ",\"out\":\"" + EscapeJson(Path.GetFullPath(outPath)) + "\"}");
                Console.Out.Flush();
                return 0;
            }
            catch (Exception ex)
            {
                Console.WriteLine(
                    "{\"ok\":false,\"stage\":\"exception\",\"message\":\"" +
                    EscapeJson(ex.Message) + "\",\"hresult\":\"0x" +
                    ex.HResult.ToString("X8") + "\"}");
                return 9;
            }
            finally
            {
                if (paramsPtr != IntPtr.Zero)
                {
                    Marshal.FreeCoTaskMem(paramsPtr);
                }
                if (captureClient != null)
                {
                    Marshal.ReleaseComObject(captureClient);
                }
                if (audioClient != null)
                {
                    Marshal.ReleaseComObject(audioClient);
                }
            }
        }
    }
}
