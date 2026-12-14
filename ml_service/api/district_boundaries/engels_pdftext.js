ObjC.import('Foundation'); ObjC.import('PDFKit');
function run(f) {const d=$.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(f[0])); console.log('PAGES='+d.pageCount); for(let i=0;i<Number(d.pageCount);i++) console.log('---PAGE '+(i+1)+'---\n'+ObjC.unwrap(d.pageAtIndex(i).string));}
