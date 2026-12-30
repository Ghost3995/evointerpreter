using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Threading;
using System.Threading.Tasks;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Media.Audio;
using Windows.Win32.Security;
using Windows.Win32.System.Com;
using Windows.Win32.System.Com.StructuredStorage;
using Windows.Win32.System.Variant;

namespace TeamsAudioCapture;

[SupportedOSPlatform("windows10.0.20348.0")]
internal sealed class ActivateHandler : IActivateAudioInterfaceCompletionHandler
{
    private readonly TaskCompletionSource<IAudioClient> _tcs =
        new(TaskCreationOptions.RunContinuationsAsynchronously);

    public Task<IAudioClient> Task => _tcs.Task;

    public void ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation)
    {
        try
        {
            if (activateOperation is null)
            {
                _tcs.TrySetException(new InvalidOperationException("Activation operation was null."));
                return;
            }

            activateOperation.GetActivateResult(out HRESULT hrResult, out object? activatedInterface);
            if (hrResult.Failed)
            {
                _tcs.TrySetException(Marshal.GetExceptionForHR(hrResult.Value)
                    ?? new COMException("GetActivateResult failed", hrResult.Value));
                return;
            }

            if (activatedInterface is IAudioClient audioClient)
            {
                _tcs.TrySetResult(audioClient);
            }
            else
            {
                _tcs.TrySetException(new InvalidCastException("Activated interface is not IAudioClient."));
            }
        }
        catch (Exception ex)
        {
            _tcs.TrySetException(ex);
        }
    }
}

[SupportedOSPlatform("windows10.0.20348.0")]
internal static class Program
{
    private const int SampleRate = 48000;
    private const int Channels = 2;
    private const int BitsPerSample = 16;
    private const int BlockAlign = Channels * (BitsPerSample / 8); // 4 bytes
    private const int BytesPer20Ms = (SampleRate / 50) * BlockAlign; // 960 * 4 = 3840 bytes

    [MTAThread]
    private static int Main(string[] args)
    {
        uint targetPid = 0;
        bool includeTree = true;

        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--pid" && i + 1 < args.Length && uint.TryParse(args[i + 1], out uint pid))
            {
                targetPid = pid;
                i++;
            }
            else if (args[i] == "--exclude")
            {
                includeTree = false;
            }
        }

        if (targetPid == 0)
        {
            Console.Error.WriteLine("Usage: TeamsAudioCapture --pid <PID> [--exclude]");
            return 2;
        }

        try
        {
            InitCom();
            return RunCaptureCore(targetPid, includeTree).GetAwaiter().GetResult();
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"ERROR: {ex.GetType().Name}: {ex.Message}");
            return 1;
        }
    }

    private static unsafe void InitCom()
    {
        PInvoke.CoInitializeEx(null, COINIT.COINIT_MULTITHREADED);
    }

    private static async Task<int> RunCaptureCore(uint targetPid, bool includeTree)
    {
        (Task<IAudioClient> task, IntPtr blobPtr) = StartActivateProcessLoopback(targetPid, includeTree);
        try
        {
            IAudioClient audioClient = await task;
            InitializeAndStream(audioClient);
            return 0;
        }
        finally
        {
            Marshal.FreeHGlobal(blobPtr);
        }
    }

    private static unsafe (Task<IAudioClient> Task, IntPtr BlobPtr) StartActivateProcessLoopback(uint targetPid, bool includeTree)
    {
        var activationParams = new AUDIOCLIENT_ACTIVATION_PARAMS
        {
            ActivationType = AUDIOCLIENT_ACTIVATION_TYPE.AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK,
            Anonymous = new AUDIOCLIENT_ACTIVATION_PARAMS._Anonymous_e__Union
            {
                ProcessLoopbackParams = new AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS
                {
                    TargetProcessId = targetPid,
                    ProcessLoopbackMode = includeTree
                        ? PROCESS_LOOPBACK_MODE.PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE
                        : PROCESS_LOOPBACK_MODE.PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE
                }
            }
        };

        int paramsSize = sizeof(AUDIOCLIENT_ACTIVATION_PARAMS);
        IntPtr blobPtr = Marshal.AllocHGlobal(paramsSize);
        try
        {
            Buffer.MemoryCopy(&activationParams, (void*)blobPtr, paramsSize, paramsSize);

            var propVariant = new PROPVARIANT();
            propVariant.Anonymous.Anonymous.vt = VARENUM.VT_BLOB;
            propVariant.Anonymous.Anonymous.Anonymous.blob.cbSize = (uint)paramsSize;
            propVariant.Anonymous.Anonymous.Anonymous.blob.pBlobData = (byte*)blobPtr;

            var handler = new ActivateHandler();
            Guid iidAudioClient = typeof(IAudioClient).GUID;

            HRESULT hr = PInvoke.ActivateAudioInterfaceAsync(
                PInvoke.VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
                in iidAudioClient,
                propVariant,
                handler,
                out IActivateAudioInterfaceAsyncOperation? _);

            Marshal.ThrowExceptionForHR(hr.Value);
            return (handler.Task, blobPtr);
        }
        catch
        {
            Marshal.FreeHGlobal(blobPtr);
            throw;
        }
    }

    private static unsafe void InitializeAndStream(IAudioClient audioClient)
    {
        var wfx = new WAVEFORMATEX
        {
            wFormatTag = 1, // WAVE_FORMAT_PCM
            nChannels = Channels,
            nSamplesPerSec = SampleRate,
            wBitsPerSample = BitsPerSample,
            nBlockAlign = BlockAlign,
            nAvgBytesPerSec = SampleRate * BlockAlign,
            cbSize = 0
        };

        // 200ms buffer in 100-ns units
        long bufferDuration = 2_000_000;
        uint streamFlags = PInvoke.AUDCLNT_STREAMFLAGS_LOOPBACK | PInvoke.AUDCLNT_STREAMFLAGS_EVENTCALLBACK;

        audioClient.Initialize(
            AUDCLNT_SHAREMODE.AUDCLNT_SHAREMODE_SHARED,
            streamFlags,
            bufferDuration,
            0,
            &wfx,
            null);

        using var readyEvent = new AutoResetEvent(false);
        HANDLE eventHandle = (HANDLE)readyEvent.SafeWaitHandle.DangerousGetHandle();

        audioClient.SetEventHandle(eventHandle);

        Guid iidCapture = typeof(IAudioCaptureClient).GUID;
        audioClient.GetService(&iidCapture, out object captureObj);
        var captureClient = (IAudioCaptureClient)captureObj;

        using Stream stdout = Console.OpenStandardOutput();
        byte[] silenceChunk = new byte[BytesPer20Ms];
        byte[] copyBuf = new byte[BytesPer20Ms * 16];

        audioClient.Start();
        Console.Error.WriteLine("READY 48000 2 16");
        Console.Error.Flush();

        var cts = new CancellationTokenSource();
        Console.CancelKeyPress += (_, e) =>
        {
            e.Cancel = true;
            cts.Cancel();
        };

        _ = Task.Run(() =>
        {
            try
            {
                using Stream stdin = Console.OpenStandardInput();
                byte[] b = new byte[1];
                while (stdin.Read(b, 0, 1) > 0) { }
            }
            catch { }
            cts.Cancel();
        });

        while (!cts.IsCancellationRequested)
        {
            bool signaled = readyEvent.WaitOne(20);
            bool gotAudio = false;

            while (!cts.IsCancellationRequested)
            {
                captureClient.GetNextPacketSize(out uint packetFrames);
                if (packetFrames == 0)
                    break;

                byte* pData = null;
                captureClient.GetBuffer(&pData, out uint numFrames, out uint flags, null, null);
                try
                {
                    int byteCount = (int)numFrames * BlockAlign;
                    if (byteCount > 0)
                    {
                        gotAudio = true;
                        if (copyBuf.Length < byteCount)
                            copyBuf = new byte[byteCount];

                        if ((flags & (uint)_AUDCLNT_BUFFERFLAGS.AUDCLNT_BUFFERFLAGS_SILENT) != 0 || pData is null)
                        {
                            Array.Clear(copyBuf, 0, byteCount);
                        }
                        else
                        {
                            Marshal.Copy((IntPtr)pData, copyBuf, 0, byteCount);
                        }

                        stdout.Write(copyBuf, 0, byteCount);
                    }
                }
                finally
                {
                    captureClient.ReleaseBuffer(numFrames);
                }
            }

            // Pad silence when WASAPI stops delivering packets so downstream VAD triggers immediately.
            if (!gotAudio && !signaled)
            {
                stdout.Write(silenceChunk, 0, silenceChunk.Length);
            }

            stdout.Flush();
        }

        audioClient.Stop();
    }
}
