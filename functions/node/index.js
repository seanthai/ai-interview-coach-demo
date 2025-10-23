import functions from "firebase-functions";
import admin from "firebase-admin";
import puppeteer from "puppeteer-core";
import chromium from "chrome-aws-lambda";

admin.initializeApp();
const db = admin.firestore();
const bucket = admin.storage().bucket();

export const generateResumePDF = functions
  .region("asia-southeast1")
  .runWith({memory: "1GB",timeoutSeconds: 120})
  .https.onRequest(async (req, res) => {
    try {
      if (req.method !== "POST") {
        return res.status(405).json({ error: "Only POST requests allowed" });
      }

      // Verify JWT
      const authHeader = req.headers.authorization;
      if (!authHeader || !authHeader.startsWith("Bearer ")) {
        return res.status(401).json({ error: "Missing or invalid Authorization header" });
      }
      const idToken = authHeader.split("Bearer ")[1];
      let decodedToken;
      try {
        decodedToken = await admin.auth().verifyIdToken(idToken);
      } catch (error) {
        return res.status(401).json({ error: "Invalid token" });
      }
      const uid = decodedToken.uid;

      // Validate input
      const { resume_ref } = req.body;
      if (!resume_ref) {
        return res.status(400).json({ error: "Missing parameter: resume_ref" });
      }

      // Fetch resume data
      const resumeDocRef = db.collection("resumes").doc(resume_ref);
      const resumeSnapshot = await resumeDocRef.get();
      if (!resumeSnapshot.exists) {
        return res.status(404).json({ error: "Resume document not found" });
      }
      const resumeData = resumeSnapshot.data();
      const htmlContent = resumeData?.html_output;
      const handle = resumeData?.handle;

      if (!htmlContent) {
        return res.status(400).json({ error: "HTML resume data not found" });
      }
      if (!handle) {
        return res.status(400).json({ error: "Handle field is missing in resume object" });
      }

      // Launch browser with chrome-aws-lambda
      const browser = await puppeteer.launch({
        args: chromium.args,
        executablePath: await chromium.executablePath,
        headless: chromium.headless
      });

      const page = await browser.newPage();
      await page.setContent(htmlContent, { waitUntil: "networkidle0" });
      const pdfBuffer = await page.pdf({ format: "A4" });
      await browser.close();

      // Upload PDF to Firebase Storage
      const filePath = `users/${uid}/resumes/${handle}.pdf`;
      const file = bucket.file(filePath);
      await file.save(pdfBuffer, {
        metadata: { contentType: "application/pdf" },
        resumable: false
      });
      await file.makePublic(); // optional
      const downloadUrl = `https://storage.googleapis.com/${bucket.name}/${filePath}`;

      // Update Firestore
      await resumeDocRef.update({ resume_url: downloadUrl });
      const userDocRef = db.collection("users").doc(uid);
      await userDocRef.set({ resume_url: downloadUrl }, { merge: true });

      return res.json({
        resume_ref,
        download_url: downloadUrl
      });

    } catch (error) {
      console.error("Error generating PDF:", error);
      return res.status(500).json({ error: "Internal server error", details: error.message });
    }
  });
