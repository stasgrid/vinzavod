"""Isolated PDF parser. Limits apply before importing the parser or reading input."""
import io
import resource
import sys

MAX_INPUT = 2 * 1024 * 1024
MAX_TEXT = 160_000
MAX_STREAM = 4 * 1024 * 1024


def main():
    # Some Python builds reserve a large unmapped arena at interpreter startup.
    # Bound additional address space, including parser imports, by 256 MiB.
    with open('/proc/self/statm') as process_memory:
        initial_space = int(process_memory.read().split()[0]) * resource.getpagesize()
    memory_limit = initial_space + 256 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        from pypdf import Configuration, PdfReader, overwrite_configuration
        data = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(data) > MAX_INPUT:
            return 1
        configuration = Configuration(
            maximum_declared_stream_length=MAX_STREAM,
            array_based_stream_maximum_output_length=MAX_STREAM,
            jbig2_maximum_output_length=MAX_STREAM,
            lzw_maximum_output_length=MAX_STREAM,
            run_length_maximum_output_length=MAX_STREAM,
            zlib_maximum_output_length=MAX_STREAM,
            brotli_maximum_output_length=MAX_STREAM,
            image_maximum_buffer_size=MAX_STREAM,
            stream_decoding_work_maximum_length=2 * MAX_STREAM,
            stream_parsing_work_maximum_count=100_000,
            page_tree_maximum_entries=1000,
            page_tree_maximum_page_entries=10_000,
            xform_maximum_invocations_per_extraction=100,
            jbig2dec_binary=None,
        )
        overwrite_configuration(configuration)
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted or len(reader.pages) > 100:
            return 1
        parts, total = [], 0
        for page in reader.pages:
            fragments = 0

            def check_fragment(text, *_):
                nonlocal fragments
                fragments += len(text)
                if total + fragments > MAX_TEXT:
                    raise ValueError('Document text budget exceeded')

            text = page.extract_text(visitor_text=check_fragment) or ''
            total += len(text) + bool(parts)
            if total > MAX_TEXT:
                return 1
            parts.append(text)
        text = '\n'.join(parts)
        if not text.strip() or '\x00' in text:
            return 1
        sys.stdout.buffer.write(text.encode('utf-8'))
        return 0
    except Exception:
        # The parent reports one sanitized rejection without parser diagnostics.
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
